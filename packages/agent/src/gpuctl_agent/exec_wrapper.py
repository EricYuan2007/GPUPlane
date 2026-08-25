"""Durable process wrapper used by RunnerManager.

The wrapper is in the training process group, survives an agent-process crash,
and atomically records the command's real exit code for a restarted agent.
stdout/stderr are inherited from RunnerManager's persistent log files.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
from pathlib import Path


def _write_result(path: Path, exit_code: int) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"exit_code": exit_code}))
    os.replace(tmp, path)


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--result", required=True)
    parser.add_argument("--lease", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    ns = parser.parse_args()
    command = ns.command[1:] if ns.command[:1] == ["--"] else ns.command
    if not command:
        return 127

    lease = open(ns.lease, "a+b")  # noqa: SIM115
    fcntl.flock(lease.fileno(), fcntl.LOCK_EX)
    child = subprocess.Popen(command)  # noqa: S603

    def forward(signum, _frame) -> None:
        with contextlib.suppress(ProcessLookupError):
            child.send_signal(signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    code = child.wait()
    _write_result(Path(ns.result), code)
    return code


if __name__ == "__main__":
    sys.exit(main())
