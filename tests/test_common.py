"""Common package: ids, enums, WS protocol round-trip."""

from gpuctl_common.enums import JobStatus, MetricDirection, guess_metric_direction
from gpuctl_common.ids import is_id, new_id
from gpuctl_common.ws import (
    HelloMsg,
    JobStatusMsg,
    LogBatchMsg,
    parse_agent_msg,
)


def test_new_id_prefix_and_uniqueness():
    ids = {new_id("job") for _ in range(1000)}
    assert len(ids) == 1000
    for i in ids:
        assert i.startswith("job_")
        assert is_id(i, "job")
        assert not is_id(i, "run")


def test_is_id_rejects_garbage():
    assert not is_id("", "job")
    assert not is_id("job_", "job")
    assert not is_id("job_!!!invalid!!!", "job")
    assert not is_id(None, "job")  # type: ignore[arg-type]


def test_job_status_terminal():
    assert JobStatus.SUCCEEDED.is_terminal
    assert JobStatus.FAILED.is_terminal
    assert JobStatus.CANCELLED.is_terminal
    assert not JobStatus.RUNNING.is_terminal
    assert not JobStatus.QUEUED.is_terminal
    assert not JobStatus.LOST.is_terminal  # LOST is recoverable via reconcile


def test_guess_metric_direction():
    assert guess_metric_direction("eval/accuracy") == MetricDirection.MAXIMIZE
    assert guess_metric_direction("f1") == MetricDirection.MAXIMIZE
    assert guess_metric_direction("train/loss") == MetricDirection.MINIMIZE


def test_import_run_discovers_config_argv_and_log_metadata(tmp_path):
    from gpuctl_cli.main import _discover_import_metadata

    (tmp_path / "training_args.json").write_text('{"learning_rate": 0.001, "epochs": 3}')
    (tmp_path / "command.txt").write_text('python train.py --name "trial one"')
    (tmp_path / "stdout.log").write_text("start\ndone\n")

    metadata = _discover_import_metadata(tmp_path)
    assert metadata["source_config"] == {"learning_rate": 0.001, "epochs": 3}
    assert metadata["argv"] == ["python", "train.py", "--name", "trial one"]
    assert metadata["imported_logs"][0]["line_count"] == 2
    assert metadata["imported_logs"][0]["tail"] == "start\ndone\n"


def test_agent_backup_contains_logs_runtime_and_spool(tmp_path):
    import tarfile

    from gpuctl_cli.main import _create_agent_backup

    jobs = tmp_path / "jobs"
    data = tmp_path / "agent"
    (jobs / "job_1" / "attempt-1").mkdir(parents=True)
    (jobs / "job_1" / "attempt-1" / "stdout.log").write_text("training\n")
    (data / "spool").mkdir(parents=True)
    (data / "spool" / "events.jsonl").write_text('{"type":"event"}\n')
    archive = _create_agent_backup(data, jobs, tmp_path / "backup.tar.gz")

    with tarfile.open(archive) as bundle:
        names = bundle.getnames()
    assert "manifest.json" in names
    assert "jobs/job_1/attempt-1/stdout.log" in names
    assert "spool/events.jsonl" in names
    assert guess_metric_direction("perplexity") == MetricDirection.MINIMIZE


def test_ws_roundtrip():
    msg = parse_agent_msg({"type": "hello", "node_name": "n1", "agent_version": "0.1.0",
                           "hardware": {}, "labels": ["a100"]})
    assert isinstance(msg, HelloMsg)
    assert msg.node_name == "n1"

    js = parse_agent_msg({"type": "job_status", "job_id": "job_x", "attempt": 1,
                          "status": "SUCCEEDED", "exit_code": 0})
    assert isinstance(js, JobStatusMsg)

    lb = parse_agent_msg({"type": "log_batch", "job_id": "job_x", "attempt": 1,
                          "stream": "stdout", "seq": 3, "lines": ["a", "b"]})
    assert isinstance(lb, LogBatchMsg)
    assert lb.seq == 3


def test_ws_unknown_type_raises():
    import pytest
    with pytest.raises(ValueError):
        parse_agent_msg({"type": "nonsense"})
