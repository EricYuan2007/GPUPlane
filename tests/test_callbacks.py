"""v0.2 SDK framework callbacks — exercised with fake trainer objects since
neither lightning nor transformers is a (test-)dependency."""

from __future__ import annotations

import importlib.util
from types import SimpleNamespace

import pytest

from gpuctl import callbacks
from gpuctl.callbacks import GpuctlHFTrainerCallback, GpuctlLightningCallback


@pytest.fixture()
def recorded(monkeypatch):
    calls: list[tuple[dict[str, float], int | None]] = []
    finished: list[str] = []
    monkeypatch.setattr(callbacks.run, "log",
                        lambda metrics, step=None, **kw: calls.append((metrics, step)))
    monkeypatch.setattr(callbacks.run, "finish", lambda status="SUCCEEDED": finished.append(status))
    return calls, finished


def _pl_available():
    return bool(importlib.util.find_spec("lightning") or importlib.util.find_spec("pytorch_lightning"))


def _hf_available():
    return bool(importlib.util.find_spec("transformers"))


def _make_lightning(monkeypatch, **kw):
    if not _pl_available():  # base class fell back to object: flip the guard for the test
        monkeypatch.setattr(callbacks, "_PL_AVAILABLE", True)
    return GpuctlLightningCallback(**kw)


def _make_hf(monkeypatch, **kw):
    if not _hf_available():
        monkeypatch.setattr(callbacks, "_HF_AVAILABLE", True)
    return GpuctlHFTrainerCallback(**kw)


# ---------------------------------------------------------------- lightning


def test_lightning_train_batch_throttled(recorded, monkeypatch):
    calls, _ = recorded
    cb = _make_lightning(monkeypatch, every_n_train_steps=10)
    trainer = SimpleNamespace(global_step=5, callback_metrics={"train/loss": 1.5})
    cb.on_train_batch_end(trainer, None, None, None, 0)
    assert calls == []                                    # step 5 % 10 -> skipped
    trainer.global_step = 20
    cb.on_train_batch_end(trainer, None, None, None, 0)
    assert calls == [({"train/loss": 1.5}, 20)]


def test_lightning_val_epoch_and_sanity_check(recorded, monkeypatch):
    calls, _ = recorded
    cb = _make_lightning(monkeypatch)
    trainer = SimpleNamespace(global_step=7, callback_metrics={"val/loss": 0.9},
                              sanity_checking=True)
    cb.on_validation_epoch_end(trainer, None)
    assert calls == []                                    # sanity-check pass ignored
    trainer.sanity_checking = False
    cb.on_validation_epoch_end(trainer, None)
    assert calls == [({"val/loss": 0.9}, 7)]


def test_lightning_non_scalars_skipped(recorded, monkeypatch):
    calls, _ = recorded
    cb = _make_lightning(monkeypatch, every_n_train_steps=1)
    trainer = SimpleNamespace(global_step=1, callback_metrics={
        "loss": 2.0, "epoch_label": "ep3", "curve": [1, 2, 3]})
    cb.on_train_batch_end(trainer, None, None, None, 0)
    assert calls == [({"loss": 2.0}, 1)]


def test_lightning_train_end_finishes(recorded, monkeypatch):
    _, finished = recorded
    _make_lightning(monkeypatch).on_train_end(None, None)
    _make_lightning(monkeypatch, finish_on_train_end=False).on_train_end(None, None)
    assert finished == ["SUCCEEDED"]


# ---------------------------------------------------------------- hf trainer


def test_hf_on_log(recorded, monkeypatch):
    calls, _ = recorded
    cb = _make_hf(monkeypatch)
    state = SimpleNamespace(global_step=100)
    cb.on_log(None, state, None, logs={"loss": 0.5, "learning_rate": 2e-5, "note": "x"})
    assert calls == [({"loss": 0.5, "learning_rate": 2e-05}, 100)]


def test_hf_empty_logs_and_no_step(recorded, monkeypatch):
    calls, _ = recorded
    cb = _make_hf(monkeypatch)
    cb.on_log(None, SimpleNamespace(global_step=None), None, logs=None)
    cb.on_log(None, SimpleNamespace(global_step=None), None, logs={"loss": 1.0})
    assert calls == [({"loss": 1.0}, None)]


def test_hf_train_end_finishes(recorded, monkeypatch):
    _, finished = recorded
    _make_hf(monkeypatch).on_train_end(None, None, None)
    assert finished == ["SUCCEEDED"]


# ---------------------------------------------------------------- guards


@pytest.mark.skipif(_pl_available(), reason="framework installed: guard not reachable")
def test_lightning_guard_without_framework():
    with pytest.raises(ImportError, match="lightning"):
        GpuctlLightningCallback()


@pytest.mark.skipif(_hf_available(), reason="framework installed: guard not reachable")
def test_hf_guard_without_framework():
    with pytest.raises(ImportError, match="transformers"):
        GpuctlHFTrainerCallback()
