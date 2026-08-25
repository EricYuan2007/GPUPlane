---
name: analyze-results
description: Compare GPU training runs/checkpoints and pick the best one to keep or deploy. Use when the user asks which run/checkpoint won, to compare experiments, pick the best model, or decide what to evaluate further.
license: Apache-2.0
compatibility: claude-code>=1.0
metadata:
  category: gpu-training
  requires_mcp: gpuctl
allowed-tools:
  - mcp__gpuctl__list_jobs
  - mcp__gpuctl__list_metric_definitions
  - mcp__gpuctl__set_primary_metric
  - mcp__gpuctl__compare_runs
  - mcp__gpuctl__compare_checkpoints
  - mcp__gpuctl__get_best_checkpoint
  - mcp__gpuctl__diagnose_run
  - mcp__gpuctl__list_checkpoints
  - mcp__gpuctl__list_evaluations
  - mcp__gpuctl__evaluate_checkpoint
---

# analyze-results

Pick the best run / checkpoint from a batch of experiments. The control plane
already resolves the **primary metric** through experiment → project → global
inheritance and knows its direction — `compare_*` and `get_best_checkpoint`
rank by it. Call `list_metric_definitions` with the relevant scope to confirm
the effective choice. If none is set, use `set_primary_metric` after agreeing
on the decision scalar (otherwise "best" is undefined).

## Workflow

1. **Which runs to compare?** Gather the run ids from the user, or
   `list_jobs(status=SUCCEEDED)` → their run ids. For a single experiment,
   `get_best_checkpoint(experiment_id=…)` gives the answer directly.
2. **Compare runs** — `compare_runs(ids=[…])` returns a ranked table + a
   `best_run_id`. Read `direction` (maximize/minimize) so you describe the
   ranking correctly to the user.
3. **Compare checkpoints** — `compare_checkpoints(ids=[…])` ranks a run's
   checkpoints by their **evaluation** results (not training metrics).
   Checkpoints without evaluations show `primary_value=null` — they're
   untested, not worse. The `next_actions` field tells you which to evaluate.
   If evaluations use different suite/dataset/version values, comparison stops;
   pass the same `suite`, `dataset`, and `dataset_version` filters instead of
   ranking incomparable evidence.
4. **Confirm the best** — `get_best_checkpoint(run_id=…)` (or
   `experiment_id=…`) returns the single recommended checkpoint, preferring
   evaluation results and falling back to training-run best values.
5. **Fill evaluation gaps** — if the best run's checkpoints are unevaluated,
   `evaluate_checkpoint(checkpoint_id=…, command=[…])` queues an EVALUATE job
   (inherits the training job's working_dir/resources). Wait via
   monitor-experiment, then re-compare.

## Keep / revert loop (Karpathy autoresearch pattern)

The point of comparing is to decide what to **keep**. After picking the best
checkpoint:

- **Keep**: tell the user the checkpoint path (from `compare_checkpoints`
  entries' `.path`) to commit / tag / deploy.
- **Revert**: if a run lost, tell the user to `git revert` the config change
  that produced it and retry. The control plane records the run's config +
  source so you can attribute each result to a change.

Converge on the **single primary scalar** — don't try to optimize 5 metrics at
once. If the user has competing goals (latency vs accuracy), pick the primary
and track the rest as context, not as decision criteria.

## When there's no clear winner

- Tied best values (within float noise) → prefer the **earlier** checkpoint
  (less training compute) or the one with better secondary metrics.
- Best run crashed after its best checkpoint → the checkpoint is still valid;
  don't discard it just because the run `FAILED` later.
- All runs bad → say so plainly; don't manufacture a "best". Suggest the user
  change the config (LR, batch, arch) rather than evaluate more checkpoints of
  the same bad runs.

## References

See `references/metric-conventions.md` for the primary-metric setup and
`references/evaluate-command.md` for the eval-command contract
(`GPUCTL_EVAL_CHECKPOINT` env, `{"metrics": …}` output).
