"""TensorBoard adapter: live-tail TB event dirs of running jobs (Level 1 integration)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from gpuctl_tbreader import TbDirTailer, find_event_dirs

log = logging.getLogger("gpuctl.agent.tb")

SendFn = Callable[[dict[str, Any]], Awaitable[None]]

POLL_S = 3.0
RESCAN_S = 15.0
GRACE_AFTER_TERMINAL_S = 30.0
BATCH_MAX = 500


class _RunState:
    def __init__(self, run_id: str, working_dir: str, tb_dir: str | None):
        self.run_id = run_id
        self.working_dir = working_dir
        self.tb_dir = tb_dir
        self.tailers: dict[str, TbDirTailer] = {}
        self.last_rescan = 0.0
        self.terminal_at: float | None = None


class TbManager:
    def __init__(self, send: SendFn, seqreg):
        self.send = send
        self.seqreg = seqreg
        self.runs: dict[str, _RunState] = {}
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def attach(self, run_id: str, working_dir: str, tb_dir: str | None) -> None:
        if run_id not in self.runs:
            self.runs[run_id] = _RunState(run_id, working_dir, tb_dir)
            log.info("tb adapter attached: run=%s dir=%s (tb_dir=%s)", run_id, working_dir, tb_dir)

    def mark_terminal(self, run_id: str) -> None:
        if st := self.runs.get(run_id):
            st.terminal_at = asyncio.get_event_loop().time()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="tb-manager")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        loop = asyncio.get_event_loop()
        while not self._stop.is_set():
            now = loop.time()
            for run_id in list(self.runs):
                st = self.runs[run_id]
                if st.terminal_at and now - st.terminal_at > GRACE_AFTER_TERMINAL_S:
                    await self._poll_run(st)   # final flush
                    del self.runs[run_id]
                    continue
                try:
                    await self._poll_run(st)
                except Exception as e:
                    log.warning("tb poll failed for %s: %s", run_id, e)
            await asyncio.sleep(POLL_S)

    async def _poll_run(self, st: _RunState) -> None:
        loop = asyncio.get_event_loop()
        if loop.time() - st.last_rescan > RESCAN_S:
            st.last_rescan = loop.time()
            roots: list[Path] = []
            if st.tb_dir:
                roots.append(Path(st.tb_dir))
            roots.append(Path(st.working_dir))
            for root in roots:
                for d in find_event_dirs(root):
                    key = str(d)
                    if key not in st.tailers:
                        log.info("tb tailer started: %s (run=%s)", d, st.run_id)
                        st.tailers[key] = TbDirTailer(d, from_start=False)
        points = []
        for tailer in st.tailers.values():
            points.extend(tailer.poll())
        if not points:
            return
        key = f"run_metrics:{st.run_id}"
        for i in range(0, len(points), BATCH_MAX):
            chunk = points[i:i + BATCH_MAX]
            seq = self.seqreg.add(key, len(chunk))
            await self.send({"type": "run_metrics",
                             "batch": {"run_id": st.run_id, "seq": seq,
                                       "points": [p.model_dump() for p in chunk]}})
