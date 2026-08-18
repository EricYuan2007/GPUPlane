# evaluate_checkpoint command contract

`evaluate_checkpoint` queues an EVALUATE job that runs your eval script. The
job's environment is pre-populated so the script can find the checkpoint
without the caller passing paths around:

| env var | value |
|---|---|
| `GPUCTL_EVAL_CHECKPOINT` | absolute path to the checkpoint |
| `GPUCTL_EVAL_ID` | the evaluation id (for result correlation) |

## The eval command must

1. Load the checkpoint at `$GPUCTL_EVAL_CHECKPOINT`.
2. Run the eval suite on the held-out set.
3. Write its results as JSON to a path derived from the eval id — the runner
   reads this on success. Concretely, write to
   `GPUCTL_EVAL_OUTPUT` (if set) or `$GPUCTL_EVAL_ID.result.json` in the
   working_dir, with shape `{"metrics": {"eval/loss": 0.31, "eval/accuracy": 0.88}, "runtime_s": 12.3}`.

## Minimal eval.py

```python
import json, os
ckpt = os.environ["GPUCTL_EVAL_CHECKPOINT"]
# ... load ckpt, run eval, compute metrics ...
metrics = {"eval/loss": loss, "eval/accuracy": acc}
out = os.environ.get("GPUCTL_EVAL_OUTPUT") or f"{os.environ['GPUCTL_EVAL_ID']}.result.json"
json.dump({"metrics": metrics, "runtime_s": runtime}, open(out, "w"))
```

## What to pass to evaluate_checkpoint

```
evaluate_checkpoint(
  checkpoint_id="ckpt_…",
  command=["python", "eval.py", "--suite", "heldout"],
  suite="heldout",          # free-form label; groups results
  dataset="imdb-test",       # free-form; for your own bookkeeping
)
```

The EVALUATE job **inherits the training job's `working_dir` and `resources`**
(the eval script lives next to train.py and usually wants the same GPU shape).
Only override `working_dir`/`resources` via the REST endpoint if your eval
lives elsewhere.

## After the job finishes

- `SUCCEEDED` → metrics land on the checkpoint; `compare_checkpoints` and
  `get_best_checkpoint` now see it.
- `FAILED` → `explain_failure(run_id)` on the eval run; common causes: missing
  checkpoint file (path wrong), OOM during eval (batch too big), missing dep.
