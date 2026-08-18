"""Retention & downsampling worker (design §4.3): node metrics rolled up 1m/5m.

raw  : kept 24h
1m   : kept 7d
5m   : kept 30d
Run training metrics are low-frequency and kept at full resolution.
"""

from __future__ import annotations

import asyncio
import contextlib

from gpuctl_common.timeutil import now_ms
from gpuctl_server.ctx import AppCtx

INTERVAL_S = 60.0
RAW_KEEP_MS = 24 * 3600 * 1000
M1_KEEP_MS = 7 * 24 * 3600 * 1000
M5_KEEP_MS = 30 * 24 * 3600 * 1000


class RollupWorker:
    def __init__(self, ctx: AppCtx):
        self.ctx = ctx
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="rollup")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        while not self.ctx.stop_event.is_set():
            try:
                await self.tick()
            except Exception as e:
                import logging
                logging.getLogger("gpuctl.rollup").exception("rollup tick failed: %s", e)
            await asyncio.sleep(INTERVAL_S)

    async def tick(self) -> None:
        db = self.ctx.db
        now = now_ms()
        async with db.tx() as conn:
            # raw -> 1m
            await conn.execute(
                """
                INSERT OR REPLACE INTO node_metrics_rollup
                (node_id, name, granularity, bucket_ts, min, max, avg, last, cnt)
                SELECT node_id, name, '1m', (ts/60000)*60000,
                       MIN(value), MAX(value), AVG(value),
                       (SELECT value FROM node_metrics_raw b
                         WHERE b.node_id=a.node_id AND b.name=a.name
                           AND (b.ts/60000)*60000 = (a.ts/60000)*60000
                         ORDER BY ts DESC LIMIT 1),
                       COUNT(*)
                FROM node_metrics_raw a WHERE ts < ? GROUP BY node_id, name, (ts/60000)*60000
                """, (now - RAW_KEEP_MS,))
            await conn.execute("DELETE FROM node_metrics_raw WHERE ts < ?", (now - RAW_KEEP_MS,))
            # 1m -> 5m
            await conn.execute(
                """
                INSERT OR REPLACE INTO node_metrics_rollup
                (node_id, name, granularity, bucket_ts, min, max, avg, last, cnt)
                SELECT node_id, name, '5m', (bucket_ts/300000)*300000,
                       MIN(min), MAX(max),
                       SUM(avg*cnt)*1.0/MAX(SUM(cnt),1),
                       (SELECT last FROM node_metrics_rollup b
                         WHERE b.node_id=a.node_id AND b.name=a.name AND b.granularity='1m'
                           AND (b.bucket_ts/300000)*300000 = (a.bucket_ts/300000)*300000
                         ORDER BY bucket_ts DESC LIMIT 1),
                       SUM(cnt)
                FROM node_metrics_rollup a
                WHERE granularity='1m' AND bucket_ts < ?
                GROUP BY node_id, name, (bucket_ts/300000)*300000
                """, (now - M1_KEEP_MS,))
            await conn.execute("DELETE FROM node_metrics_rollup WHERE granularity='1m' AND bucket_ts < ?",
                               (now - M1_KEEP_MS,))
            await conn.execute("DELETE FROM node_metrics_rollup WHERE granularity='5m' AND bucket_ts < ?",
                               (now - M5_KEEP_MS,))
