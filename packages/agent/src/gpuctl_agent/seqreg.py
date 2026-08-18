"""Monotonic per-stream sequence registry, seeded from server cursors on reconnect.

Server dedups via ingest_cursors keyed by stream; agent restarts must not restart
seqs at 0 (the server cursor would reject everything as "already seen").
"""


class SeqRegistry:
    def __init__(self) -> None:
        self._counters: dict[str, int] = {}

    def seed(self, cursors: dict[str, int]) -> None:
        for k, v in cursors.items():
            self._counters[k] = max(v, self._counters.get(k, 0))

    def add(self, key: str, n: int = 1) -> int:
        """Advance by n and return the new (end) value."""
        self._counters[key] = self._counters.get(key, 0) + n
        return self._counters[key]

    def get(self, key: str) -> int:
        return self._counters.get(key, 0)
