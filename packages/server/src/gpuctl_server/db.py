"""SQLite access layer.

NOTE: design doc §3 listed SQLAlchemy 2.x; implementation uses aiosqlite directly.
Rationale: single-writer SQLite with hand SQL is simpler to reason about, has fewer
deps, and keeps full control over WAL/transaction semantics at personal scale.
The repository functions in store.py are the single access point, so swapping the
engine later is contained.

Single shared connection; writes serialized through an asyncio.Lock (tx()).
All timestamps are int ms. JSON blob columns are TEXT (serialized by store.py).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  description TEXT DEFAULT '',
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS experiments (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  UNIQUE (project_id, name)
);

CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL,
  agent_version TEXT DEFAULT '',
  labels TEXT DEFAULT '[]',
  hardware TEXT DEFAULT '{}',
  last_heartbeat_at INTEGER,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS gpu_slots (
  id TEXT PRIMARY KEY,
  node_id TEXT NOT NULL REFERENCES nodes(id),
  gpu_index INTEGER NOT NULL,
  model TEXT DEFAULT '',
  vram_mb INTEGER DEFAULT 0,
  owner_job_id TEXT,
  UNIQUE (node_id, gpu_index)
);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  type TEXT NOT NULL,
  status TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 0,
  runner TEXT NOT NULL DEFAULT 'process',
  working_dir TEXT DEFAULT '',
  command TEXT NOT NULL,
  env TEXT DEFAULT '{}',
  resources TEXT NOT NULL DEFAULT '{"gpu":1}',
  node_selector TEXT,
  watch_dirs TEXT DEFAULT '[]',
  tb_dir TEXT,
  tags TEXT DEFAULT '{}',
  attempt INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 1,
  dispatch_fails INTEGER NOT NULL DEFAULT 0,
  image TEXT NOT NULL DEFAULT '',
  project_id TEXT,
  experiment_id TEXT,
  node_id TEXT,
  created_at INTEGER NOT NULL,
  started_at INTEGER, finished_at INTEGER,
  exit_code INTEGER,
  failure_reason TEXT DEFAULT '',
  cancel_requested INTEGER NOT NULL DEFAULT 0
  ,dispatch_sent_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs(status, priority DESC, created_at);

CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  job_id TEXT,
  attempt INTEGER,
  node_id TEXT,
  project_id TEXT,
  experiment_id TEXT,
  name TEXT DEFAULT '',
  source TEXT NOT NULL,
  status TEXT NOT NULL,
  config TEXT DEFAULT '{}',
  env_snapshot TEXT,
  created_at INTEGER NOT NULL,
  started_at INTEGER, finished_at INTEGER,
  summary TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_exp ON runs(experiment_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_id);

CREATE TABLE IF NOT EXISTS run_ingest_tokens (
  token_hash TEXT NOT NULL,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (token_hash, run_id)
);
CREATE INDEX IF NOT EXISTS idx_run_ingest_tokens_run ON run_ingest_tokens(run_id);

CREATE TABLE IF NOT EXISTS metric_definitions (
  name TEXT PRIMARY KEY,
  display_name TEXT DEFAULT '',
  direction TEXT,
  scope TEXT DEFAULT 'train',
  is_primary INTEGER NOT NULL DEFAULT 0,
  unit TEXT DEFAULT '',
  created_at INTEGER NOT NULL DEFAULT 0
);

-- Metric metadata is global, while the primary choice follows the ownership
-- hierarchy experiment -> project -> global. Separate tables give SQLite real
-- foreign keys and exactly one override per scope without polymorphic ids.
CREATE TABLE IF NOT EXISTS project_primary_metrics (
  project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  metric_name TEXT NOT NULL REFERENCES metric_definitions(name) ON DELETE CASCADE,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment_primary_metrics (
  experiment_id TEXT PRIMARY KEY REFERENCES experiments(id) ON DELETE CASCADE,
  metric_name TEXT NOT NULL REFERENCES metric_definitions(name) ON DELETE CASCADE,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS metrics_raw (
  run_id TEXT NOT NULL,
  ts INTEGER NOT NULL,
  step INTEGER,
  name TEXT NOT NULL,
  value REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_metrics_raw ON metrics_raw(run_id, name, ts);

CREATE TABLE IF NOT EXISTS metrics_rollup (
  run_id TEXT NOT NULL,
  name TEXT NOT NULL,
  granularity TEXT NOT NULL,
  bucket_ts INTEGER NOT NULL,
  min REAL, max REAL, avg REAL, last REAL, cnt INTEGER,
  PRIMARY KEY (run_id, name, granularity, bucket_ts)
);

CREATE TABLE IF NOT EXISTS node_metrics_raw (
  node_id TEXT NOT NULL,
  ts INTEGER NOT NULL,
  name TEXT NOT NULL,
  value REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_node_metrics ON node_metrics_raw(node_id, name, ts);

CREATE TABLE IF NOT EXISTS node_metrics_rollup (
  node_id TEXT NOT NULL,
  name TEXT NOT NULL,
  granularity TEXT NOT NULL,
  bucket_ts INTEGER NOT NULL,
  min REAL, max REAL, avg REAL, last REAL, cnt INTEGER,
  PRIMARY KEY (node_id, name, granularity, bucket_ts)
);

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  ts INTEGER NOT NULL,
  type TEXT NOT NULL,
  severity TEXT NOT NULL,
  run_id TEXT, job_id TEXT, node_id TEXT,
  step INTEGER,
  message TEXT DEFAULT '',
  context TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, ts);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(type, ts);

CREATE TABLE IF NOT EXISTS checkpoints (
  id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  step INTEGER, epoch REAL,
  path TEXT NOT NULL,
  size_bytes INTEGER DEFAULT 0,
  fingerprint TEXT DEFAULT '',
  parent_id TEXT,
  metadata TEXT DEFAULT '{}',
  created_at INTEGER NOT NULL,
  UNIQUE (run_id, path)
);

CREATE TABLE IF NOT EXISTS evaluations (
  id TEXT PRIMARY KEY,
  checkpoint_id TEXT NOT NULL REFERENCES checkpoints(id),
  job_id TEXT, run_id TEXT,
  suite TEXT DEFAULT '', dataset TEXT DEFAULT '', dataset_version TEXT DEFAULT '',
  metrics TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'SUCCEEDED',
  runtime_s REAL,
  created_at INTEGER NOT NULL
);

-- server-side log tail: only the last N lines per job (full text stays on the agent)
CREATE TABLE IF NOT EXISTS log_lines (
  job_id TEXT NOT NULL,
  stream TEXT NOT NULL,
  seq INTEGER NOT NULL,
  ts INTEGER NOT NULL,
  line TEXT NOT NULL,
  PRIMARY KEY (job_id, stream, seq)
);
CREATE INDEX IF NOT EXISTS idx_log_lines ON log_lines(job_id, stream, seq DESC);

CREATE TABLE IF NOT EXISTS ingest_cursors (
  stream TEXT NOT NULL,      -- e.g. 'sys_metrics:<node>', 'run_metrics:<run>', 'logs:<job>'
  seq INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (stream)
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;"
        )
        await self.conn.executescript(SCHEMA)
        await self._migrate()
        await self.conn.commit()

    async def _migrate(self) -> None:
        """Idempotent column adds for pre-v0.2 databases (CREATE IF NOT EXISTS only
        creates; it never alters existing tables)."""
        cols = {r[1] for r in await (await self._c().execute("PRAGMA table_info(jobs)")).fetchall()}
        if "image" not in cols:
            await self._c().execute("ALTER TABLE jobs ADD COLUMN image TEXT NOT NULL DEFAULT ''")
        await self._c().execute(
            "INSERT OR IGNORE INTO schema_migrations(version,applied_at) "
            "VALUES (1, CAST(strftime('%s','now') AS INTEGER)*1000)"
        )
        if "dispatch_sent_at" not in cols:
            await self._c().execute("ALTER TABLE jobs ADD COLUMN dispatch_sent_at INTEGER")
        await self._c().execute(
            "INSERT OR IGNORE INTO schema_migrations(version,applied_at) "
            "VALUES (2, CAST(strftime('%s','now') AS INTEGER)*1000)"
        )
        # Older concurrent writers could leave multiple primaries. Keep the
        # newest one, then make the invariant database-enforced.
        primaries = list(await (
            await self._c().execute(
                "SELECT name FROM metric_definitions WHERE is_primary=1 "
                "ORDER BY created_at DESC, name DESC"
            )
        ).fetchall())
        for row in primaries[1:]:
            await self._c().execute(
                "UPDATE metric_definitions SET is_primary=0 WHERE name=?", (row[0],)
            )
        await self._c().execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_metric_definitions_one_primary "
            "ON metric_definitions(is_primary) WHERE is_primary=1"
        )
        await self._c().execute(
            "INSERT OR IGNORE INTO schema_migrations(version,applied_at) "
            "VALUES (3, CAST(strftime('%s','now') AS INTEGER)*1000)"
        )
        await self._c().execute(
            "INSERT OR IGNORE INTO schema_migrations(version,applied_at) "
            "VALUES (4, CAST(strftime('%s','now') AS INTEGER)*1000)"
        )

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()
            self.conn = None

    def _c(self) -> aiosqlite.Connection:
        assert self.conn is not None, "database not connected"
        return self.conn

    async def execute(self, sql: str, params: tuple = ()) -> aiosqlite.Cursor:
        async with self._write_lock:
            cur = await self._c().execute(sql, params)
            await self._c().commit()
            return cur

    async def executemany(self, sql: str, params: list[tuple]) -> None:
        async with self._write_lock:
            await self._c().executemany(sql, params)
            await self._c().commit()

    async def fetchone(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        async with self._write_lock:
            cur = await self._c().execute(sql, params)
            row = await cur.fetchone()
            return dict(row) if row is not None else None

    async def fetchall(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        async with self._write_lock:
            cur = await self._c().execute(sql, params)
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    @asynccontextmanager
    async def tx(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialized IMMEDIATE transaction for read-modify-write sequences."""
        async with self._write_lock:
            conn = self._c()
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

    async def backup(self, dest: Path) -> None:
        """Online backup via the SQLite backup API (WAL-safe, serialized with writers)."""
        dest.parent.mkdir(parents=True, exist_ok=True)
        async with self._write_lock, aiosqlite.connect(dest) as target:
            await self._c().backup(target)


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def loads(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return default
