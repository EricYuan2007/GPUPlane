"""Environment snapshot: best-effort capture for reproducibility (record, never rebuild)."""

from __future__ import annotations

import asyncio
import logging
import shutil
import socket
import sys

log = logging.getLogger("gpuctl.agent.envsnap")

KEY_PKGS = ["torch", "transformers", "trl", "peft", "accelerate", "deepspeed", "datasets",
            "lightning", "flash-attn", "vllm"]


async def _run(*cmd: str, cwd: str | None, timeout_s: float = 8.0) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        return out.decode(errors="replace").strip()
    except Exception:
        return ""


async def capture(working_dir: str, argv: list[str], cuda_version: str, driver: str) -> dict:
    snap: dict = {"argv": argv, "hostname": socket.gethostname(),
                  "python": sys.version.split()[0], "cuda": cuda_version, "driver": driver}
    cwd = working_dir or None
    if shutil.which("git"):
        snap["git_commit"] = await _run("git", "rev-parse", "HEAD", cwd=cwd)
        snap["git_repo"] = await _run("git", "rev-parse", "--show-toplevel", cwd=cwd)
        status = await _run("git", "status", "--porcelain", cwd=cwd)
        if snap["git_commit"]:
            snap["git_dirty"] = bool(status)
    return snap
