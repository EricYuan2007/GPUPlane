"""ULID generation with type prefixes (job_01J..., run_01J...)."""

from __future__ import annotations

import os
import time

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def ulid(ts_ms: int | None = None) -> str:
    """Generate a ULID string (26 chars, Crockford base32)."""
    if ts_ms is None:
        ts_ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")
    # 48-bit timestamp, 80-bit randomness
    ts_part = ""
    t = ts_ms & ((1 << 48) - 1)
    for _ in range(10):
        ts_part = _CROCKFORD[t & 31] + ts_part
        t >>= 5
    rand_part = ""
    for _ in range(16):
        rand_part = _CROCKFORD[rand & 31] + rand_part
        rand >>= 5
    return ts_part + rand_part


def new_id(prefix: str) -> str:
    """Generate a prefixed ULID, e.g. new_id('job') -> 'job_01J...'."""
    return f"{prefix}_{ulid()}"


def is_id(value: str, prefix: str) -> bool:
    if not isinstance(value, str):
        return False
    head = prefix + "_"
    if not value.startswith(head) or len(value) != len(head) + 26:
        return False
    return all(c in _CROCKFORD for c in value[len(head):])
