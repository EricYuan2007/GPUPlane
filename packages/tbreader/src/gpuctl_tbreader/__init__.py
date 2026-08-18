"""TensorBoard event tailing (design §7.4, research §5.2).

Key pitfalls handled here (validated 2026-08):
1. Modern PyTorch SummaryWriter writes scalars as *tensor* summaries — Scalars()
   is often empty; we read Tensors() and decode with tensorboard's numpy util.
2. Default size_guidance silently downsamples (10k points) — disabled explicitly.
3. The last record of a live file can be half-written (CRC/DataLoss errors) —
   poll() catches and retries next cycle.
4. On training restart (step rollback) the accumulator purges; we detect shrink
   and reset the emitted cursor (server accepts duplicate steps with distinct ts).
"""

from __future__ import annotations

import logging
from pathlib import Path

from gpuctl_common.models import MetricPoint

log = logging.getLogger("gpuctl.tbreader")

_SIZE_GUIDANCE = {"scalars": 0, "tensors": 0, "images": 0, "histograms": 0, "audio": 0}

EVENT_FILE_PREFIX = "events.out.tfevents"


def find_event_dirs(root: Path, max_depth: int = 4) -> list[Path]:
    """Find directories containing TensorBoard event files under root."""
    root = Path(root)
    if not root.exists():
        return []
    found: list[Path] = []
    def _walk(d: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = list(d.iterdir())
        except OSError:
            return
        if any(e.name.startswith(EVENT_FILE_PREFIX) for e in entries if e.is_file()):
            found.append(d)
            return  # don't descend into a tb dir
        for e in entries:
            if e.is_dir() and not e.name.startswith("."):
                _walk(e, depth + 1)
    _walk(root, 0)
    return found


class TbDirTailer:
    """Incrementally reads one TB event directory.

    from_start=False (live tail, used by the agent): content already present at
    attach time is skipped — a fresh run must not inherit previous runs' history
    from a reused logdir. from_start=True drains everything (import-run).
    """

    def __init__(self, path: Path, from_start: bool = True):
        from tensorboard.backend.event_processing.event_accumulator import EventAccumulator
        self.path = Path(path)
        self._from_start = from_start
        self._primed = False
        self._acc_cls = EventAccumulator
        self.acc = EventAccumulator(str(path), size_guidance=_SIZE_GUIDANCE)
        self._emitted: dict[tuple[str, str], int] = {}   # (kind, tag) -> count emitted
        self._files: dict[str, int] = {}                 # event file -> size, last poll

    def _event_files(self) -> dict[str, int]:
        try:
            return {p.name: p.stat().st_size for p in self.path.iterdir()
                    if p.name.startswith(EVENT_FILE_PREFIX) and p.is_file()}
        except OSError:
            return {}

    def _reset(self) -> None:
        log.info("tb dir %s: event files removed/truncated (training restart?), "
                 "re-reading from scratch", self.path)
        self.acc = self._acc_cls(str(self.path), size_guidance=_SIZE_GUIDANCE)
        self._emitted.clear()
        # after a reset the current content is "the new beginning" even in live-tail
        # mode: the run restarted and its fresh history belongs to it
        self._primed = True

    def poll(self) -> list[MetricPoint]:
        # The accumulator never notices a vanished/replaced file (keeps stale data),
        # so watch the file set ourselves: any known file gone or shrunk -> full reset.
        files = self._event_files()
        if any(name not in files or files[name] < size for name, size in self._files.items()):
            self._reset()
        self._files = files
        try:
            self.acc.Reload()
        except Exception as e:  # DataLossError & friends: half-written record, retry later
            log.debug("tb reload %s failed (will retry): %s", self.path, e)
            return []
        try:
            tags = self.acc.Tags()
        except Exception as e:
            log.debug("tb tags %s failed: %s", self.path, e)
            return []
        if not self._primed:
            self._primed = True
            if not self._from_start:
                # live-tail attach: mark pre-existing content as consumed, don't emit it
                for kind, tag_list in (("s", tags.get("scalars", [])), ("t", tags.get("tensors", []))):
                    for tag in tag_list:
                        try:
                            evs = self.acc.Scalars(tag) if kind == "s" else self.acc.Tensors(tag)
                            self._emitted[(kind, tag)] = len(evs)
                        except (KeyError, ValueError):
                            continue
                skipped = sum(self._emitted.values())
                if skipped:
                    log.info("tb tail %s: skipping %d pre-existing point(s)", self.path, skipped)
                return []
        out: list[MetricPoint] = []
        out.extend(self._drain("s", tags.get("scalars", [])))
        out.extend(self._drain("t", tags.get("tensors", [])))
        return out

    def _drain(self, kind: str, tags: list[str]) -> list[MetricPoint]:
        from tensorboard.util import tensor_util
        out: list[MetricPoint] = []
        for tag in tags:
            key = (kind, tag)
            try:
                evs = (self.acc.Scalars(tag) if kind == "s" else self.acc.Tensors(tag))
            except (KeyError, ValueError):
                continue
            done = self._emitted.get(key, 0)
            if len(evs) < done:      # accumulator purged (training restarted)
                done = 0
            for ev in evs[done:]:
                try:
                    if kind == "s":
                        value = float(ev.value)
                    else:
                        arr = tensor_util.make_ndarray(ev.tensor_proto)
                        if arr.size != 1:
                            continue  # skip non-scalar tensors (histograms etc.)
                        value = float(arr.reshape(()))
                except Exception:
                    continue
                out.append(MetricPoint(name=tag, ts=int(ev.wall_time * 1000),
                                       step=int(ev.step), value=value))
            self._emitted[key] = len(evs)
        return out
