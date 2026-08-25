"""ProcessRunner + RunnerManager (design §7.2).

Process-group discipline: start_new_session=True so the training process and its
children (dataloader workers!) form one process group; cancellation kills the whole
group (SIGTERM -> grace -> SIGKILL) and reaps with proc.wait(). Single-PID kill
would orphan grandchildren and risks PID-reuse misfires (cpython#127049).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gpuctl_common.models import DispatchJob
from gpuctl_common.timeutil import now_ms

log = logging.getLogger("gpuctl.agent.runner")

SendFn = Callable[[dict[str, Any]], Awaitable[None]]

OOM_PATTERN = re.compile(
    r"(CUDA out of memory|CUDNN_STATUS_ALLOC_FAILED|"
    r"cudaErrorMemoryAllocation|torch\.OutOfMemoryError|"
    r"OOM when allocating|out of memory)",
    re.IGNORECASE,
)

KILL_GRACE_S = 5.0
MAX_LINE_BYTES = 8192


@dataclass
class RunningJob:
    payload: DispatchJob
    proc: asyncio.subprocess.Process
    dir: Path
    started_at: int = 0
    cancel_requested: bool = False
    saw_oom: bool = False
    log_files: dict[str, Any] = field(default_factory=dict)


class RunnerManager:
    def __init__(self, jobs_dir: Path, send: SendFn, seqreg):
        self.jobs_dir = jobs_dir
        self.send = send
        self.seqreg = seqreg
        self.running: dict[str, RunningJob] = {}  # job_id -> RunningJob
        self._exit_tasks: dict[str, asyncio.Task] = {}
        # called with (job_id, run_id) after a terminal status is reported;
        # main wires this to tb/ckpt final-flush
        self.on_terminal: Callable[[str, str], None] | None = None

    # ------------------------------------------------------------ dispatch

    async def start_job(
        self, payload: DispatchJob, *, server_http: str, sdk_token: str | None, cuda_version: str, driver: str
    ) -> None:
        job = payload.job
        job_dir = self.jobs_dir / job.id / f"attempt-{payload.attempt}"
        job_dir.mkdir(parents=True, exist_ok=True)

        # agent env minus the agent's own GPUCTL_* config: GPUCTL_AGENT_CONFIG /
        # GPUCTL_TOKEN etc. must never leak into job processes (P9). The job's
        # GPUCTL_* vars are set explicitly below; an explicit job-level var wins.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GPUCTL_")}
        env.update(job.env)
        env["PYTHONUNBUFFERED"] = "1"
        env["GPUCTL_RUN_ID"] = payload.run_id
        env["GPUCTL_JOB_ID"] = job.id
        env["GPUCTL_SERVER"] = server_http
        if sdk_token:
            env["GPUCTL_TOKEN"] = sdk_token
        # zero-install SDK: make `import gpuctl` work inside the job even when
        # the job runs its own python (conda etc.) — the SDK we inject is the
        # version-matched one from the agent's environment. An explicit
        # PYTHONPATH in the job spec wins (user opted into their own layout).
        if "PYTHONPATH" not in job.env:
            try:
                import gpuctl

                # __file__ -> <src>/gpuctl/__init__.py; PYTHONPATH needs <src>
                sdk_src = os.path.dirname(os.path.dirname(os.path.abspath(gpuctl.__file__)))  # noqa: ASYNC240
                env["PYTHONPATH"] = sdk_src + (
                    os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
                )
            except ImportError:  # agent installed without the SDK: job carries on
                log.warning("gpuctl sdk not importable in agent env; no PYTHONPATH injection")
        if payload.allocated_gpu_indexes:
            env["CUDA_VISIBLE_DEVICES"] = ",".join(str(i) for i in payload.allocated_gpu_indexes)
        # EVALUATE jobs: default result path inside the job dir (a stable, writable
        # location the eval command can rely on); an explicit override wins. Write
        # back to job.env so _read_eval_result can find the resolved path at finish.
        if job.type.value == "EVALUATE" and "GPUCTL_EVAL_OUTPUT" not in env:
            env["GPUCTL_EVAL_OUTPUT"] = str(job_dir / "eval_result.json")
            job.env["GPUCTL_EVAL_OUTPUT"] = env["GPUCTL_EVAL_OUTPUT"]

        cwd = job.working_dir or None
        if cwd:
            cwd = os.path.expanduser(cwd)  # noqa: ASYNC240  (~ resolves on the agent machine; pure string op)
        if cwd and not Path(cwd).exists():  # noqa: ASYNC240  (fast local stat)
            await self._report(
                job.id, payload.attempt, "FAILED", exit_code=None, failure_reason="DISPATCH_FAILED"
            )
            await self._log_line(
                job.id, payload.attempt, "stderr", f"[gpuctl] working_dir does not exist: {cwd}"
            )
            return

        stdout_f = open(job_dir / "stdout.log", "a", encoding="utf-8", buffering=1)  # noqa: ASYNC230,SIM115  (open for the job's lifetime)
        stderr_f = open(job_dir / "stderr.log", "a", encoding="utf-8", buffering=1)  # noqa: ASYNC230,SIM115

        is_docker = job.runner.value == "docker"
        if is_docker and not job.image:
            await self._log_line(
                job.id, payload.attempt, "stderr", "[gpuctl] runner=docker requires an image")
            await self._report(
                job.id, payload.attempt, "FAILED", exit_code=None, failure_reason="DISPATCH_FAILED")
            stdout_f.close()
            stderr_f.close()
            return

        if is_docker:
            argv = self._docker_argv(job, env, payload, job_dir)
            spawn_cwd = None         # docker -w handles the in-container workdir
        else:
            argv = job.command
            spawn_cwd = cwd

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=spawn_cwd,
                env=None if is_docker else env,   # docker passes env via -e flags
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=not is_docker,  # docker kill targets the container, not a pgid
            )
        except (FileNotFoundError, PermissionError, OSError) as e:
            await self._log_line(job.id, payload.attempt, "stderr", f"[gpuctl] spawn failed: {e}")
            await self._report(
                job.id, payload.attempt, "FAILED", exit_code=None, failure_reason="DISPATCH_FAILED"
            )
            stdout_f.close()
            stderr_f.close()
            return

        rj = RunningJob(
            payload=payload,
            proc=proc,
            dir=job_dir,
            started_at=now_ms(),
            log_files={"stdout": stdout_f, "stderr": stderr_f},
        )
        self.running[job.id] = rj
        (job_dir / "runtime.json").write_text(
            json.dumps(
                {
                    "job_id": job.id,
                    "attempt": payload.attempt,
                    "run_id": payload.run_id,
                    "pid": proc.pid,
                    "pgid": proc.pid,
                    "command": job.command,
                    "cwd": cwd,
                    "started_at": rj.started_at,
                },
                indent=2,
            )
        )

        from gpuctl_agent.envsnap import capture

        snap = await capture(cwd or ".", job.command, cuda_version, driver)

        await self._report(job.id, payload.attempt, "RUNNING", env_snapshot=snap)
        rj.readers = [  # type: ignore[attr-defined]
            asyncio.create_task(self._pump(rj, proc.stdout, "stdout")),
            asyncio.create_task(self._pump(rj, proc.stderr, "stderr")),
        ]
        self._exit_tasks[job.id] = asyncio.create_task(self._wait_and_finish(rj))

    # ------------------------------------------------------------ log pump

    async def _pump(self, rj: RunningJob, stream, name: str) -> None:
        """Read lines, tee to local file, batch upstream.

        seq is per-(job,stream) monotonic via SeqRegistry; batch.seq = seq of the
        first line in the batch (server stores seq+i, dedups by cursor).
        """
        assert stream is not None
        pending: list[str] = []
        last_flush = now_ms()
        while True:
            try:
                raw = await stream.readline()
            except (ValueError, asyncio.LimitOverrunError):
                continue
            if not raw:
                break
            line = raw.decode(errors="replace").rstrip("\n")
            if len(line) > MAX_LINE_BYTES:
                line = line[:MAX_LINE_BYTES] + " ...[truncated]"
            rj.log_files[name].write(line + "\n")
            if OOM_PATTERN.search(line):
                rj.saw_oom = True
            pending.append(line)
            if len(pending) >= 200 or now_ms() - last_flush > 1000:
                await self._flush_lines(rj, name, pending)
                pending = []
                last_flush = now_ms()
        if pending:
            await self._flush_lines(rj, name, pending)

    async def _flush_lines(self, rj: RunningJob, stream: str, lines: list[str]) -> None:
        key = f"logs:{rj.payload.job.id}:{stream}"
        start_seq = self.seqreg.add(key, len(lines)) - len(lines) + 1
        await self.send(
            {
                "type": "log_batch",
                "job_id": rj.payload.job.id,
                "attempt": rj.payload.attempt,
                "stream": stream,
                "seq": start_seq,
                "lines": lines,
            }
        )

    async def _log_line(self, job_id: str, attempt: int, stream: str, line: str) -> None:
        await self.send(
            {
                "type": "log_batch",
                "job_id": job_id,
                "attempt": attempt,
                "stream": stream,
                "seq": 1,
                "lines": [line],
            }
        )

    # ------------------------------------------------------------ lifecycle

    async def _wait_and_finish(self, rj: RunningJob) -> None:
        proc = rj.proc
        exit_code = await proc.wait()
        # drain log pumps
        for t in getattr(rj, "readers", []):
            try:
                await asyncio.wait_for(t, timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                t.cancel()
        for f in rj.log_files.values():
            with contextlib.suppress(Exception):
                f.close()
        self.running.pop(rj.payload.job.id, None)

        if exit_code == 0:
            status, reason = "SUCCEEDED", ""
        elif rj.cancel_requested:
            status, reason = "CANCELLED", "CANCELLED"
        else:
            status = "FAILED"
            if rj.saw_oom:
                reason = "OOM"
            elif exit_code is not None and exit_code < 0:
                reason = f"SIGNAL({-exit_code})"
            else:
                reason = "EXIT_CODE"
        runtime = rj.dir / "runtime.json"
        try:
            meta = json.loads(runtime.read_text())
            meta.update({"finished_at": now_ms(), "exit_code": exit_code})
            runtime.write_text(json.dumps(meta, indent=2))
        except OSError:
            pass
        # EVALUATE jobs have a stronger success contract than ordinary commands:
        # exit 0 without a valid result must fail instead of stranding the
        # server-side Evaluation in QUEUED forever.
        eval_result = None
        if status == "SUCCEEDED" and rj.payload.job.type.value == "EVALUATE":
            eval_result = self._read_eval_result(rj)
            if eval_result is None:
                status, reason = "FAILED", "EVALUATION_RESULT_INVALID"
        await self._report(
            rj.payload.job.id, rj.payload.attempt, status, exit_code=exit_code,
            failure_reason=reason, eval_result=eval_result)
        if self.on_terminal:
            try:
                self.on_terminal(rj.payload.job.id, rj.payload.run_id)
            except Exception as e:
                log.warning("on_terminal hook failed: %s", e)

    @staticmethod
    def _read_eval_result(rj) -> dict | None:
        """Read the JSON the eval command wrote to GPUCTL_EVAL_OUTPUT. Returns
        {"metrics": {...}, ...} or None (never raises — a malformed result must not
        mask the job's own success)."""
        out = rj.payload.job.env.get("GPUCTL_EVAL_OUTPUT")
        if not out:
            return None
        try:
            data = json.loads(Path(out).read_text())
            return data if isinstance(data, dict) else {"metrics": data}
        except (OSError, ValueError) as e:
            log.warning("eval result unreadable at %s: %s", out, e)
            return None

    @staticmethod
    def _docker_argv(job, env: dict, payload, job_dir: Path) -> list[str]:
        """Build `docker run` argv mirroring ProcessRunner semantics: env via -e,
        allocated GPUs via --gpus, working dir via -w, auto-remove on exit. The
        container name is stable (job + attempt) so cancel can target it with
        `docker kill` regardless of the wrapper process's pid."""
        name = f"gpuctl-{job.id}-a{payload.attempt}"
        argv = ["docker", "run", "--rm", "--name", name]
        gpus = payload.allocated_gpu_indexes
        if gpus:
            argv += ["--gpus", f'device={",".join(str(i) for i in gpus)}']
        controlled = {
            "PYTHONUNBUFFERED", "GPUCTL_RUN_ID", "GPUCTL_JOB_ID", "GPUCTL_SERVER",
            "GPUCTL_TOKEN", "GPUCTL_EVAL_OUTPUT", "GPUCTL_EVAL_CHECKPOINT",
            "CUDA_VISIBLE_DEVICES",
        }
        for k in sorted(set(job.env) | controlled):
            if k not in env:
                continue
            v = env[k]
            argv += ["-e", f"{k}={v}"]
        wd = job.working_dir
        if wd:
            host_wd = os.path.abspath(os.path.expanduser(wd))
            argv += ["-v", f"{host_wd}:{host_wd}", "-w", host_wd]
        # mount the job dir so eval results / logs are reachable inside
        argv += ["-v", f"{job_dir}:{job_dir}"]
        argv.append(job.image)
        argv += job.command
        return argv

    async def cancel(self, job_id: str) -> None:
        rj = self.running.get(job_id)
        if rj is None:
            return
        rj.cancel_requested = True
        if rj.payload.job.runner.value == "docker":
            # docker kill -> SIGTERM to the container's PID 1; --rm reaps on exit.
            # The wrapper process (docker run) exits when the container dies.
            name = f"gpuctl-{job_id}-a{rj.payload.attempt}"
            log.info("cancel docker job %s: docker kill -s TERM %s", job_id, name)
            try:
                p = await asyncio.create_subprocess_exec(
                    "docker", "kill", "-s", "TERM", name,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await asyncio.wait_for(p.wait(), timeout=5)
            except (TimeoutError, OSError) as e:
                log.warning("docker kill failed for job %s: %s", job_id, e)
            try:
                await asyncio.wait_for(rj.proc.wait(), timeout=KILL_GRACE_S)
            except TimeoutError:
                with contextlib.suppress(OSError):
                    p2 = await asyncio.create_subprocess_exec(
                        "docker", "kill", "-s", "KILL", name,
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                    await p2.wait()
                await rj.proc.wait()
            return
        pgid = os.getpgid(rj.proc.pid)
        log.info("cancel job %s: SIGTERM pgid %d", job_id, pgid)
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError) as e:
            log.warning("SIGTERM failed for job %s: %s", job_id, e)
            return
        try:
            await asyncio.wait_for(rj.proc.wait(), timeout=KILL_GRACE_S)
        except TimeoutError:
            log.warning("job %s ignored SIGTERM, SIGKILL pgid %d", job_id, pgid)
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGKILL)
            await rj.proc.wait()  # reap

    async def _report(
        self,
        job_id: str,
        attempt: int,
        status: str,
        *,
        exit_code: int | None = None,
        failure_reason: str = "",
        env_snapshot: dict | None = None,
        eval_result: dict | None = None,
    ) -> None:
        await self.send(
            {
                "type": "job_status",
                "job_id": job_id,
                "attempt": attempt,
                "status": status,
                "exit_code": exit_code,
                "failure_reason": failure_reason,
                "env_snapshot": env_snapshot,
                "eval_result": eval_result,
            }
        )

    # ------------------------------------------------------------ reconcile

    def local_state(self) -> dict:
        return {
            "running": [
                {"job_id": j, "attempt": rj.payload.attempt, "pid": rj.proc.pid}
                for j, rj in self.running.items()
                if rj.proc.returncode is None
            ],
            "exited": [],  # processes that exited while offline are reaped in-process;
            # v0.1 keeps only live state; terminal during offline is reported
            # by _wait_and_finish through the spool (job_status is spooled).
        }

    async def shutdown(self) -> None:
        for job_id in list(self.running):
            await self.cancel(job_id)
