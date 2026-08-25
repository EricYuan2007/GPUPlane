# submit examples

Concrete `submit_job` commands for common cases. The `working_dir` must be the
path on the **agent host** (where the gpuctl-agent runs), not your laptop.

## MNIST (smoke test)

```
submit_job(
  command=["python", "train.py", "--epochs", "5", "--max-steps", "200"],
  working_dir="/home/eric/projects/mnist",
  name="mnist-smoke",
  gpus=1,
  project="mnist",
)
```

`train.py` logs `train/loss` and `eval/loss` via the GPUPlane SDK
(`from gpuctl import run; run.log({"train/loss": loss}, step=step)`).

## HuggingFace SFT

```
submit_job(
  command=["torchrun", "--nproc_per_node=1", "sft_train.py",
           "--model", "Qwen/Qwen2.5-0.5B", "--dataset", "data.jsonl",
           "--epochs", "3", "--batch_size", "4", "--grad_accum", "4"],
  working_dir="/home/eric/projects/hf-sft",
  name="qwen-sft-v1",
  gpus=1,
  project="hf-sft",
  experiment="qwen2.5-0.5b",
  env={"WANDB_DISABLED": "true", "HF_HUB_OFFLINE": "1"},
  watch_dirs=["output", "checkpoints"],
)
```

## CPU-only debug run (no GPU slot)

```
submit_job(command=["python", "train.py", "--smoke"], working_dir="/path",
           name="debug", gpus=0, cpu_only=True, priority=50)
```

Use this to validate the command/paths before burning a GPU slot.

## OOM-retry pattern

After an OOM, change the external config/script first, then retry the **same** job id:

```
# (user edits train.py batch_size 8 -> 4)
retry_job(job_id="job_…")
```

`retry_job` re-queues the stored command in place. If the batch size is embedded
in the stored command or env, submit a new corrected job instead — retry cannot
edit those fields and an unchanged OOM will fail again.
