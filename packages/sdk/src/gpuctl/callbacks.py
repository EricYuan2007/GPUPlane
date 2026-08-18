"""Framework callbacks (v0.2) — thin adapters, zero hard dependencies.

Importing this module never requires lightning / transformers; the framework
base class is resolved at import time and instantiation raises a helpful
ImportError only when the framework is actually missing.

    from gpuctl.callbacks import GpuctlLightningCallback, GpuctlHFTrainerCallback

    trainer = lightning.Trainer(callbacks=[GpuctlLightningCallback()])
    trainer = transformers.Trainer(..., callbacks=[GpuctlHFTrainerCallback()])

Metrics are forwarded as-is from trainer.callback_metrics / HF logs — the SDK
already batches and never raises, so the callbacks add no failure surface.
"""

from __future__ import annotations

import contextlib
import importlib
from typing import Any

from gpuctl._run import run


def _try_base(module: str, attr: str) -> Any:
    with contextlib.suppress(ImportError):
        return getattr(importlib.import_module(module), attr)
    return object


_PlCallbackBase: Any = _try_base("lightning.pytorch.callbacks", "Callback")
if _PlCallbackBase is object:  # lightning's pre-rename package
    _PlCallbackBase = _try_base("pytorch_lightning.callbacks", "Callback")
_PL_AVAILABLE = _PlCallbackBase is not object

_HFCallbackBase: Any = _try_base("transformers", "TrainerCallback")
_HF_AVAILABLE = _HFCallbackBase is not object


def _scalars(d: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in d.items():
        try:
            out[k] = float(v)  # covers 0-dim tensors and numpy scalars too
        except (TypeError, ValueError):
            continue
    return out


class GpuctlLightningCallback(_PlCallbackBase):
    """Forward trainer.callback_metrics to GPUPlane.

    every_n_train_steps throttles train-batch logging (validation epoch end is
    always logged). Keys are logged unchanged — namespace them in your module
    (e.g. self.log("train/loss", ...)) if you want the train/val split that the
    server's overfitting detector looks for.
    """

    def __init__(self, every_n_train_steps: int = 50, finish_on_train_end: bool = True) -> None:
        if not _PL_AVAILABLE:
            raise ImportError(
                "GpuctlLightningCallback needs lightning: pip install lightning")
        super().__init__()
        self.every_n_train_steps = max(1, every_n_train_steps)
        self.finish_on_train_end = finish_on_train_end

    def on_train_batch_end(self, trainer: Any, pl_module: Any, outputs: Any,
                           batch: Any, batch_idx: Any) -> None:
        step = int(getattr(trainer, "global_step", 0))
        if step % self.every_n_train_steps:
            return
        metrics = _scalars(dict(getattr(trainer, "callback_metrics", {}) or {}))
        if metrics:
            run.log(metrics, step=step)

    def on_validation_epoch_end(self, trainer: Any, pl_module: Any) -> None:
        if getattr(trainer, "sanity_checking", False):
            return
        metrics = _scalars(dict(getattr(trainer, "callback_metrics", {}) or {}))
        if metrics:
            run.log(metrics, step=int(getattr(trainer, "global_step", 0)))

    def on_train_end(self, trainer: Any, pl_module: Any) -> None:
        if self.finish_on_train_end:
            run.finish()


class GpuctlHFTrainerCallback(_HFCallbackBase):
    """Forward Hugging Face Trainer `logs` dicts to GPUPlane on each on_log."""

    def __init__(self, finish_on_train_end: bool = True) -> None:
        if not _HF_AVAILABLE:
            raise ImportError(
                "GpuctlHFTrainerCallback needs transformers: pip install transformers")
        super().__init__()
        self.finish_on_train_end = finish_on_train_end

    def on_log(self, args: Any, state: Any, control: Any,
               logs: dict[str, Any] | None = None, **kwargs: Any) -> None:
        if not logs:
            return
        step = getattr(state, "global_step", None)
        metrics = _scalars(logs)
        if metrics:
            run.log(metrics, step=int(step) if step is not None else None)

    def on_train_end(self, args: Any, state: Any, control: Any, **kwargs: Any) -> None:
        if self.finish_on_train_end:
            run.finish()
