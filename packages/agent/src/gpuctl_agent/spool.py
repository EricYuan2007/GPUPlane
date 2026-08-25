"""Local append-only spool for offline buffering (design §5.3 / §7.1).

One jsonl file per outbound stream. O_APPEND single-line atomic writes; rotation at
~100MB by truncation-from-front is overkill for personal scale — we cap by dropping
oldest via file rewrite when the file exceeds the limit.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

log = logging.getLogger("gpuctl.agent.spool")

MAX_SPOOL_BYTES = 100 * 1024 * 1024

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")


class Spool:
    def __init__(self, dir_: Path):
        self.dir = dir_
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, stream: str) -> Path:
        return self.dir / f"{_UNSAFE.sub('_', stream)}.jsonl"

    def append(self, stream: str, msg: dict[str, Any]) -> None:
        line = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        path = self._path(stream)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            if path.stat().st_size > MAX_SPOOL_BYTES:
                self._truncate_half(path)
        except OSError as e:
            log.warning("spool append failed (%s): %s", path, e)

    def read_all(self, stream: str) -> list[dict[str, Any]]:
        path = self._path(stream)
        if not path.exists():
            return []
        out = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

    def clear(self, stream: str) -> None:
        for path in (self._path(stream), self._replay_path(stream)):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def _replay_path(self, stream: str) -> Path:
        return self._path(stream).with_suffix(".replaying")

    def take(self, stream: str) -> list[dict[str, Any]]:
        """Atomically rotate the stream file away and return its messages.

        Appends that happen after the rename land in a fresh file, so nothing
        read here can be lost to a concurrent append (replay-safe).
        """
        path = self._path(stream)
        bak = self._replay_path(stream)
        # A previous process may have died after rotation but before delivery.
        # In that case the replaying file is the authoritative unacked batch.
        if not bak.exists():
            if not path.exists():
                return []
            try:
                os.replace(path, bak)
            except OSError:
                return []
        out = []
        try:
            with open(bak, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            out.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
        except OSError:
            return []
        return out

    def ack(self, stream: str) -> None:
        """Commit a prepared replay batch after every frame was delivered."""
        try:
            self._replay_path(stream).unlink(missing_ok=True)
        except OSError as e:
            log.warning("spool ack failed (%s): %s", stream, e)

    def pending_streams(self) -> list[str]:
        streams = {p.stem for p in self.dir.glob("*.jsonl")}
        streams.update(p.stem for p in self.dir.glob("*.replaying"))
        return sorted(streams)

    def _truncate_half(self, path: Path) -> None:
        # keep the newer half; cheap bounded-memory trim
        with open(path, "rb") as f:
            f.seek(MAX_SPOOL_BYTES // 2)
            f.readline()  # skip partial line
            rest = f.read()
        with open(path, "wb") as f:
            f.write(rest)
        log.warning("spool %s exceeded %dMB, dropped oldest half", path, MAX_SPOOL_BYTES // 1024**2)
