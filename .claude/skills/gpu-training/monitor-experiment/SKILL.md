---
name: monitor-experiment
description: Watch a running GPU training run for progress and anomalies, and react when it fails. Use when the user asks to monitor/watch/keep an eye on a run, or when a run may have hit OOM, loss-NaN, overfitting, or a crash.
license: Apache-2.0
compatibility: claude-code>=1.0
metadata:
  category: gpu-training
  requires_mcp: gpuctl
allowed-tools:
  - mcp__gpuctl__get_run_summary
  - mcp__gpuctl__get_job
  - mcp__gpuctl__list_events
  - mcp__gpuctl__diagnose_run
  - mcp__gpuctl__explain_failure
  - mcp__gpuctl__tail_logs
  - mcp__gpuctl__query_metrics
---

# monitor-experiment

Watch a training run and intervene on anomalies. The control plane's
EventDetector already classifies problems (OOM, loss-NaN, loss-spike,
overfitting, GPU-underutilization, disk-low, agent-disconnect); this skill is
about consuming those signals and acting, not re-deriving them.

## Default watch loop

Poll at **minute** cadence (not seconds — training is slow and the user is
often away). Each tick:

1. `get_run_summary(run_id)` — read `progress.percent`, `convergence` of the
   primary metric (trend/improving/stalled), `health.warnings`.
2. `list_events(run_id=…, severity=critical, limit=20)` — anything new since
   the last tick needs attention. `info` events (CHECKPOINT_CREATED,
   EVALUATION_FINISHED) are progress, not problems.

If everything is healthy, report a one-line status to the user and stop — do not
spam. Only escalate on `warning`/`critical`.

## Anomaly runbook

| signal (from diagnose_run / events) | action |
|---|---|
| `LOSS_NAN` (critical) | the run is poisoned — `cancel_job(confirm=True)` after telling the user; then `explain_failure` for the cause (bad LR, amp, data). |
| `OOM` (critical) | `tail_logs` to confirm, then recommend a smaller batch / gradient checkpointing / accumulation; `cancel_job` and `retry_job` once the user fixes the config. |
| `OVERFITTING_SUSPECTED` | don't cancel — flag it; `compare_checkpoints` to see if an earlier checkpoint is better, and suggest early-stopping. |
| `GPU_UNDERUTILIZED` (warning, >10min) | likely a data-loader bottleneck or CPU-bound step; tell the user to check num_workers / pin_memory, not a crash. |
| `AGENT_DISCONNECTED` / `JOB_LOST` | infra, not the model — check the agent host is up; `retry_job` once the agent reconnects. |
| `DISK_LOW` | checkpoints will fail to write — tell the user to clean `checkpoints/` or move the run. |

## Failure triage

When `get_run_summary` shows `status=FAILED` (or an OOM/NaN event fires):

1. `explain_failure(run_id)` — structured `likely_cause` + `suggested_fixes`.
   It already read the exit code, failure reason, classified events, and the
   log tail. **Read its `suggested_fixes` before doing anything else.**
2. `tail_logs(job_id, stream=stderr, tail=200)` only if `explain_failure`'s
   cause is "unknown" — to grep the traceback yourself.
3. Present the cause + fixes to the user. Do **not** auto-retry after an OOM
   or NaN without the user fixing the config — it will fail the same way.
4. Once fixed, `retry_job(job_id)` (same id, new attempt) and resume watching.

## When to stop watching

- Run reaches `SUCCEEDED` → hand off to **analyze-results** (compare / pick best
  checkpoint).
- Run `FAILED` and the user has the explanation → stop unless they ask to retry.
- User says stop → stop. Don't keep a silent background poll running.
