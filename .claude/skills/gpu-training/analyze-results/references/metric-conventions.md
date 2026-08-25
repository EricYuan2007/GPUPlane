# Primary metric conventions

`get_best_checkpoint`, `compare_runs`, and `compare_checkpoints` rank by the
**primary metric** — one scalar resolved through experiment → project → global
inheritance. Set it through the Experiments UI, MCP `set_primary_metric`, or
`PUT /api/v1/primary-metric`. `list_metric_definitions(project_id=…)` or
`list_metric_definitions(experiment_id=…)` returns the effective choice and its provenance.

For comparisons, GPUPlane uses only the most-specific scope common to every
run: same experiment → experiment selection; different experiments in one
project → project selection; different projects → global default. Pass an
explicit `metric` when a cross-project comparison should intentionally use a
different common scalar.

## Choosing the primary

| metric name | direction | when to use |
|---|---|---|
| `eval/loss` | minimize | default for most training (lower = better fit) |
| `eval/accuracy` | maximize | classification; intuitive to humans |
| `eval/loss` + early-stop | minimize | when overfitting is the failure mode |
| `val_bpb` | minimize | LM pretraining (Karpathy autoresearch convention) |
| `perplexity` | minimize | LM eval |

**Pick one.** Multi-objective optimization is out of scope for v0.3 — the
recommendation layer needs a single scalar to rank. Track other metrics as
context (they show up in `diagnose_run`'s `convergence`) but don't drive the
"best" decision.

## Direction matters

`compare_runs` returns `direction` ("maximize"/"minimize"). Read it before
describing the ranking — "best" means lowest for `eval/loss`, highest for
`eval/accuracy`. Getting this backwards is the #1 analysis mistake.

## Fallback: no evaluations yet

`get_best_checkpoint` prefers **evaluation results** (SUCCEEDED evaluations'
primary metric). If none exist, it falls back to the **training-run best
value** (the metric value at the step where the best checkpoint was saved).
The fallback is weaker — it's the training metric, not a held-out eval. If
the run has checkpoints but no evaluations, queue one with `evaluate_checkpoint`
before declaring a winner.
