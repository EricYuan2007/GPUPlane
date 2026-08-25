# CLAUDE.md — GPUPlane (mirrors AGENTS.md, the canonical agent guide)

> This file is kept in sync with `AGENTS.md`. Edit one, mirror to the other.
> Claude Code auto-loads this file; other agents (Codex/Cursor) load AGENTS.md.


> Canonical agent guidance for this repo. `CLAUDE.md` mirrors it; keep both in
> sync when editing. Load this before working in GPUPlane.

GPUPlane is an **agent-native training control plane for personal GPUs**. This
file is the short rulebook an AI agent (Claude Code, Codex, Cursor, …) follows
when running or extending it. The full design lives in `docs/`.

## What this project is (and isn't)

- **Is**: a control plane that schedules training jobs on a single workstation
  / small GPU fleet, observes them with training semantics (run / checkpoint /
  evaluation), and exposes a read+write MCP surface so an agent can drive the
  experiment loop.
- **Isn't**: a W&B/MLflow replacement (no experiment *tracking* ambition), a
  Docker/K8s orchestrator (jobs are **bare processes** on the agent host), or a
  multi-tenant cloud product.

Stay on the **bare-process + SQLite** side of the line. Do not add containers,
queues-as-a-service, or cloud SDKs to satisfy a request that "would be nicer
in the cloud" — the whole value proposition is low-infra local GPU.

## The experiment loop

```
run-experiment  →  monitor-experiment  →  analyze-results  →  (keep / revert)
submit_job         get_run_summary         compare_runs         checkpoint path
                   list_events             get_best_checkpoint  git keep/revert
                   diagnose_run            evaluate_checkpoint
```

The three skills in `.claude/skills/gpu-training/` encode this loop. Prefer
invoking them over improvising with the MCP tools directly — they carry the
conventions below.

## Conventions

### Metrics

- Training scripts **must** log metrics via the GPUPlane SDK or TensorBoard.
  Without metrics, `diagnose_run` / anomaly detection / recommendation have
  nothing to read. Metric names are namespaced (`train/loss`, `eval/loss`).
- **One primary metric** drives every "best" decision. It resolves through
  experiment → project → global inheritance; cross-scope comparisons use only
  their common scope or an explicit metric. Default `eval/loss` (minimize) or
  `eval/accuracy` (maximize). Don't multi-objective.

### Jobs

- Job `command` runs **headless** on the agent. No interactive flags (`-i`,
  REPLs, `--pdb` on error) — they hang the slot forever.
- `working_dir` is a path on the **agent host**, not the caller's machine.
- Retry (`retry_job`) reuses the job id (new attempt). After an OOM/NaN, fix
  the config before retrying — an unchanged retry fails the same way.
- Cancel is a **dangerous op**: `cancel_job(confirm=True)` only, after telling
  the user. Never auto-cancel a healthy run.

### Checkpoints & evaluation

- Checkpoints are registered by the agent's watcher (or SDK); evaluations are
  EVALUATE jobs that write `{"metrics": …}` (see the analyze-results skill's
  `references/evaluate-command.md`).
- `get_best_checkpoint` prefers **evaluation results**, falling back to
  training-run best values. The fallback is weaker — push to evaluate before
  declaring a winner.

### OOM handling (the #1 failure)

1. The EventDetector fires `OOM` (critical) from the log line + exit code.
2. `explain_failure(run_id)` returns `likely_cause="OOM"` + a `suggested_fix`.
3. Read the fix (smaller batch / grad checkpointing / accumulation) before
   retrying. Do not retry an unchanged OOM'd job.

## Code layout (uv workspace)

```
packages/common  — Pydantic protocol models (shared, zero heavy deps)
packages/sdk     — training-side SDK (httpx only)
packages/agent   — NodeMonitor / Runner / TBAdapter / CkptWatcher
packages/server  — FastAPI + Scheduler + EventDetector + semantics.py
packages/mcp     — gpuctl-mcp adapter (fastmcp 3.4.x pinned; REST client)
packages/cli     — typer CLI (lightweight; no heavy imports)
packages/tbreader — TensorBoard event parser
web/             — React + Vite + Tailwind v4 + uPlot
tests/           — pytest, asyncio_mode=auto
```

Dependency direction: `common ← sdk/agent/server/cli/mcp`. **server does not
depend on agent**, and neither depends on `mcp`. The MCP adapter is a separate
process that talks to the server over REST (design §15: a fastmcp/mcp version
break can't take down the server).

## Working in this repo

- `uv run pytest tests/ -q` — full suite (asyncio_mode=auto).
- `uv run ruff check packages/ tests/` and `uv run mypy packages/` — both must
  be clean before commit. The type checker is strict-ish; don't `# type: ignore`
  to silence — fix the annotation.
- `cd web && pnpm build` — the web build is `tsc -b` (strict) + vite; zero
  errors. Tailwind v4: semantic tokens use the **parenthesis** form
  `utility-(--color-x)` (the bracket form `utility-[--color-x]` compiles to
  invalid CSS and is silently dropped — do not reintroduce it).
- Commits are batched per feature. Match the existing commit-message style
  (`feat(v0.x): …`, body with the "what" and "why").
- `./server` and `./--help` at the repo root are stray files containing **real
  tokens** — they're in `.gitignore`; never commit them.

## Deployment (WSL personal setup)

```
rsync -az --exclude '__pycache__' packages/ WSL-LAN:~/GPUPlane/packages/
rsync -az --delete web/dist/ WSL-LAN:~/GPUPlane/web/dist/
ssh WSL-LAN '~/gpuctl-ctl.sh restart'
```

The gpuctl-mcp adapter runs as its own process:
`GPUCTL_SERVER_URL=… GPUCTL_MCP_TOKEN=<write-token> gpuctl-mcp serve --port 18602`.
Read-only tokens (read scope) disable control tools with a clear message.

## Documentation site

- Public docs site: <https://ericyuan2007.github.io/GPUPlane/> (Astro Starlight,
  lives in `docs-site/`, deployed to GitHub Pages by `.github/workflows/docs.yml`).
- Site-authored content (landing, quickstart, guides, MCP reference) lives in
  `docs-site/src/content/docs/`. The design-doc archive is **generated at build
  time** by `docs-site/scripts/sync-archive.mjs` from `docs/` — `docs/` stays the
  single source of truth for the archive; never edit `docs-site/src/content/docs/archive/`
  (it's gitignored and regenerated).
- When user-facing behavior changes (CLI, MCP tools, REST API, deployment steps,
  skill usage, core concepts), update the matching page under
  `docs-site/src/content/docs/` in the same commit.
- Illustrations: theme-aware inline-SVG components live in `docs-site/src/components/`
  (embed from `.mdx` pages); Web UI screenshots live in `docs-site/public/screenshots/`
  (regenerate by seeding a demo DB and driving the UI with Playwright — do not commit
  real tokens or real run data into screenshots).
- Local check: `cd docs-site && pnpm install && pnpm build && pnpm preview`.

## When unsure

- The design docs (`docs/03-system-design.md` §10–§11) are the source of truth
  for the semantic layer and MCP surface. Read them before changing either.
- "Would W&B do this?" is the wrong question. "Does this stay
  SQLite-grade and training-lifecycle-focused?" is the right one.
