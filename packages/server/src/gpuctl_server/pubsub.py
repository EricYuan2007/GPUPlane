"""In-memory pub/sub for live UI streams (logs, events).

Single-worker constraint: this bus is process-local by design (uvicorn runs with
one worker; see docs/03-system-design.md §3). Swap for Redis pub/sub if multi-worker
is ever needed.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from typing import Any


class PubSub:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue]] = defaultdict(set)

    def subscribe(self, topic: str, maxsize: int = 1000) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._subs[topic].add(q)
        return q

    def unsubscribe(self, topic: str, q: asyncio.Queue) -> None:
        self._subs.get(topic, set()).discard(q)

    def publish(self, topic: str, item: Any) -> None:
        for q in list(self._subs.get(topic, ())):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()  # drop oldest
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(item)


pubsub = PubSub()
