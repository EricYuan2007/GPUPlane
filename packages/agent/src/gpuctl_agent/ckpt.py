"""Checkpoint watcher: discover & register (never touches the files themselves).

- debounce: a candidate must have stable (size, mtime) for STABLE_S before registration
  (large checkpoints take minutes to write);
- fingerprint = sha256(size + head 1MB + tail 1MB) per file (fast, not a full hash);
- step extraction: `checkpoint-<step>` / `ckpt-<step>` dir names, or HF trainer_state.json.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

log = logging.getLogger("gpuctl.agent.ckpt")

SendFn = Callable[[dict[str, Any]], Awaitable[None]]

SCAN_S = 5.0
STABLE_S = 10.0
GRACE_AFTER_TERMINAL_S = 60.0
FILE_EXTS = {".pt", ".pth", ".safetensors", ".ckpt", ".bin"}
SKIP_SUFFIXES = (".tmp", ".partial", ".swp")
STEP_DIR_RE = re.compile(r"(?:checkpoint|ckpt|global_step)[-_](\d+)", re.IGNORECASE)


class _Watch:
    def __init__(self, run_id: str, dirs: list[Path]):
        self.run_id = run_id
        self.dirs = dirs
        self.seen: set[str] = set()
        self.candidates: dict[str, tuple[int, float, float]] = {}  # path -> (size, mtime, first_seen)
        self.primed: dict[str, tuple[int, float]] = {}             # path -> (size, mtime) at attach
        self.terminal_at: float | None = None


def _fingerprint_file(p: Path) -> tuple[str, int]:
    size = p.stat().st_size
    h = hashlib.sha256(str(size).encode())
    with open(p, "rb") as f:
        h.update(f.read(1024 * 1024))
        if size > 1024 * 1024:
            f.seek(max(0, size - 1024 * 1024))
            h.update(f.read(1024 * 1024))
    return h.hexdigest(), size


def _fingerprint_dir(p: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    files = sorted(f for f in p.rglob("*") if f.is_file() and not f.name.endswith(SKIP_SUFFIXES))
    for f in files:
        digest, size = _fingerprint_file(f)
        h.update(f"{f.relative_to(p)}:{digest}".encode())
        total += size
    return h.hexdigest(), total


def _step_of(p: Path) -> int | None:
    m = STEP_DIR_RE.search(p.name)
    if m:
        return int(m.group(1))
    state = p / "trainer_state.json" if p.is_dir() else p.parent / "trainer_state.json"
    if state.exists():
        try:
            data = json.loads(state.read_text())
            step = data.get("global_step")
            return int(step) if step is not None else None
        except (json.JSONDecodeError, OSError, ValueError):
            return None
    return None


class CkptWatcher:
    def __init__(self, send: SendFn):
        self.send = send
        self.watches: dict[str, _Watch] = {}
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def attach(self, run_id: str, working_dir: str, watch_dirs: list[str]) -> None:
        if run_id in self.watches:
            return
        dirs = []
        for d in watch_dirs:
            p = Path(d)
            dirs.append(p if p.is_absolute() else Path(working_dir) / d)
        w = _Watch(run_id, dirs)
        # prime: snapshot pre-existing candidates so a shared watch dir doesn't
        # attribute earlier runs' checkpoints to this run (same trick as the
        # TB tailer's from_start=False priming). Rewrites after attach DO register.
        for dp in dirs:
            if not dp.exists():
                continue
            for p in self._iter_candidates(dp, run_id=run_id):
                try:
                    w.primed[str(p.resolve())] = self._stat_of(p)  # noqa: ASYNC240
                except OSError:
                    continue
        self.watches[run_id] = w
        log.info("ckpt watcher attached: run=%s dirs=%s (primed=%d)",
                 run_id, [str(d) for d in dirs], len(w.primed))

    def mark_terminal(self, run_id: str) -> None:
        if w := self.watches.get(run_id):
            w.terminal_at = asyncio.get_event_loop().time()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="ckpt-watcher")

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
            for run_id in list(self.watches):
                w = self.watches[run_id]
                try:
                    await self._scan(w)
                except Exception as e:
                    log.warning("ckpt scan failed for %s: %s", run_id, e)
                if w.terminal_at and now - w.terminal_at > GRACE_AFTER_TERMINAL_S:
                    await self._scan(w)      # final sweep
                    del self.watches[run_id]
            await asyncio.sleep(SCAN_S)

    async def _scan(self, w: _Watch) -> None:
        now_mono = asyncio.get_event_loop().time()
        current: set[str] = set()
        for d in w.dirs:
            if not d.exists():
                continue
            for p in self._iter_candidates(d, run_id=w.run_id):
                key = str(p.resolve())  # noqa: ASYNC240 - canonical artifact ownership path
                current.add(key)
                try:
                    st_size, st_mtime = self._stat_of(p)
                except OSError:
                    continue
                prev = w.candidates.get(key)
                if prev is None or prev[0] != st_size or prev[1] != st_mtime:
                    w.candidates[key] = (st_size, st_mtime, now_mono)
        # drop vanished candidates
        for key in list(w.candidates):
            if key not in current:
                del w.candidates[key]
        # register stable ones
        for key, (_size, _mtime, first_seen) in list(w.candidates.items()):
            if key in w.seen:
                continue
            if now_mono - first_seen < STABLE_S:
                continue
            if w.primed.get(key) == (_size, _mtime):
                continue                   # pre-existing at attach, unchanged: not ours
                                           # (not marked seen — a later rewrite must register)
            p = Path(key)
            try:
                fp, total = _fingerprint_dir(p) if p.is_dir() else _fingerprint_file(p)
            except OSError:
                continue
            step = _step_of(p)
            w.seen.add(key)
            await self.send({"type": "checkpoint_seen", "run_id": w.run_id, "path": key,
                             "step": step, "size_bytes": total, "fingerprint": fp,
                             "metadata": {"kind": "dir" if p.is_dir() else "file"}})
            log.info("checkpoint registered: run=%s path=%s step=%s size=%d",
                     w.run_id, key, step, total)

    def _iter_candidates(self, d: Path, *, run_id: str):
        """Yield checkpoint artifacts below a configured watch root.

        Per-run artifact isolation adds one directory level
        (``checkpoints/<run-id>/checkpoint-N``).  Stop descending after a
        checkpoint directory is found so its model files are not registered as
        separate checkpoints.
        """
        pending = [d]
        while pending:
            root = pending.pop()
            try:
                entries = list(root.iterdir())
            except OSError:
                continue
            for e in entries:
                if e.name.endswith(SKIP_SUFFIXES):
                    continue
                try:
                    if e.is_dir():
                        # Run-scoped artifact roots share one configured watch
                        # directory.  A terminal run's watcher remains alive for
                        # a grace period, but must never claim a sibling run's
                        # newly-created subtree during that overlap.
                        if e.name.startswith("run_") and e.name != run_id:
                            continue
                        if STEP_DIR_RE.search(e.name):
                            yield e
                        elif not e.is_symlink():
                            pending.append(e)
                    elif e.is_file() and e.suffix.lower() in FILE_EXTS:
                        yield e
                except OSError:
                    continue

    def _stat_of(self, p: Path) -> tuple[int, float]:
        if p.is_file():
            st = p.stat()
            return st.st_size, st.st_mtime
        # dir: aggregate
        total, latest = 0, 0.0
        for f in p.rglob("*"):
            if f.is_file():
                st = f.stat()
                total += st.st_size
                latest = max(latest, st.st_mtime)
        return total, latest
