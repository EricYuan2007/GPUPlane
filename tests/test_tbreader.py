"""TB reader: classic scalars, tensor-scalars (modern PyTorch), incremental drain,
purge detection, and tolerance of half-written (garbage-tail) records."""

from __future__ import annotations

import time

import pytest
from tensorboard.compat.proto.event_pb2 import Event
from tensorboard.compat.proto.summary_pb2 import Summary
from tensorboard.compat.proto.tensor_pb2 import TensorProto
from tensorboard.compat.proto.tensor_shape_pb2 import TensorShapeProto
from tensorboard.compat.proto.types_pb2 import DT_FLOAT
from tensorboard.summary.writer.event_file_writer import EventFileWriter

from gpuctl_tbreader import TbDirTailer, find_event_dirs


def _writer(d) -> EventFileWriter:
    w = EventFileWriter(str(d))
    w.add_event(Event(wall_time=time.time(), file_version="brain.Event:2"))
    return w


def _add_scalar(w: EventFileWriter, tag: str, value: float, step: int) -> None:
    w.add_event(Event(wall_time=time.time(), step=step,
                      summary=Summary(value=[Summary.Value(tag=tag, simple_value=value)])))


def _add_tensor_scalar(w: EventFileWriter, tag: str, value: float, step: int) -> None:
    tp = TensorProto(dtype=DT_FLOAT, float_val=[value], tensor_shape=TensorShapeProto())
    w.add_event(Event(wall_time=time.time(), step=step,
                      summary=Summary(value=[Summary.Value(tag=tag, tensor=tp)])))


def test_find_event_dirs(tmp_path):
    w = _writer(tmp_path / "runs" / "exp1")
    (tmp_path / "runs" / "exp1").mkdir(parents=True, exist_ok=True)
    w.add_event(Event(wall_time=time.time(), step=0,
                      summary=Summary(value=[Summary.Value(tag="x", simple_value=1.0)])))
    w.flush()
    w.close()
    dirs = find_event_dirs(tmp_path)
    assert len(dirs) == 1
    assert dirs[0].name == "exp1"


def test_tailer_reads_classic_and_tensor_scalars(tmp_path):
    d = tmp_path / "tb"
    d.mkdir()
    w = _writer(d)
    _add_scalar(w, "train/loss", 0.5, 1)
    _add_tensor_scalar(w, "eval/acc", 0.9, 1)
    w.flush()

    t = TbDirTailer(d)
    pts = t.poll()
    by_tag = {p.name: p for p in pts}
    assert by_tag["train/loss"].value == pytest.approx(0.5)
    assert by_tag["train/loss"].step == 1
    assert by_tag["eval/acc"].value == pytest.approx(0.9)
    w.close()


def test_tailer_incremental_drain(tmp_path):
    d = tmp_path / "tb"
    d.mkdir()
    w = _writer(d)
    _add_scalar(w, "x", 1.0, 1)
    w.flush()
    t = TbDirTailer(d)
    first = t.poll()
    assert len(first) == 1
    assert t.poll() == []                       # nothing new

    _add_scalar(w, "x", 2.0, 2)
    _add_scalar(w, "x", 3.0, 3)
    w.flush()
    more = t.poll()
    assert [p.value for p in more] == [pytest.approx(2.0), pytest.approx(3.0)]
    w.close()


def test_tailer_tolerates_garbage_tail(tmp_path):
    d = tmp_path / "tb"
    d.mkdir()
    w = _writer(d)
    _add_scalar(w, "x", 1.0, 1)
    w.flush()
    w.close()
    # simulate a half-written record (crash mid-write)
    for f in d.iterdir():
        with open(f, "ab") as fh:
            fh.write(b"\x00\x01\x02garbagegarbage")
    t = TbDirTailer(d)
    pts = t.poll()                              # must not raise
    assert any(p.name == "x" for p in pts)


def test_tailer_purge_detection(tmp_path):
    d = tmp_path / "tb"
    d.mkdir()
    w = _writer(d)
    for i in range(5):
        _add_scalar(w, "x", float(i), i)
    w.flush()
    w.close()
    t = TbDirTailer(d)
    assert len(t.poll()) == 5

    # tensorboard purge/restart: new smaller event set in a fresh file
    for f in d.iterdir():
        f.unlink()
    w2 = _writer(d)
    _add_scalar(w2, "x", 100.0, 0)
    w2.flush()
    w2.close()
    pts = t.poll()
    assert any(p.value == pytest.approx(100.0) for p in pts)   # re-read after purge


def test_live_tail_skips_preexisting_content(tmp_path):
    """Agent attach must not inherit a reused logdir's history (from_start=False)."""
    d = tmp_path / "tb"
    d.mkdir()
    w = _writer(d)
    for i in range(10):
        _add_scalar(w, "x", float(i), i)
    w.flush()
    w.close()

    t = TbDirTailer(d, from_start=False)
    assert t.poll() == []                            # pre-existing skipped

    # new writer (fresh file, same dir) after attach -> read from its start
    w2 = _writer(d)
    _add_scalar(w2, "x", 100.0, 0)
    w2.flush()
    w2.close()
    pts = t.poll()
    assert [p.value for p in pts] == [pytest.approx(100.0)]


def test_live_tail_appends_to_existing_tag(tmp_path):
    """Old file has 10 pts of tag x at attach; new file continues tag x -> only new pts."""
    d = tmp_path / "tb"
    d.mkdir()
    w = _writer(d)
    for i in range(10):
        _add_scalar(w, "x", float(i), i)
    w.flush()
    w.close()

    t = TbDirTailer(d, from_start=False)
    t.poll()                                         # prime: skip 10

    w2 = _writer(d)
    for i in range(3):
        _add_scalar(w2, "x", 1000.0 + i, 10 + i)
    w2.flush()
    w2.close()
    pts = t.poll()
    assert len(pts) == 3
    assert pts[0].value == pytest.approx(1000.0)
