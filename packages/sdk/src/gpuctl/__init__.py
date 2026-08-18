"""GPUPlane training SDK.

Usage (design doc §8):

    from gpuctl import run

    run.init(project="qwen-sft", experiment="lr-2e5", config={...})   # optional
    run.log({"train/loss": loss.item()}, step=step)                   # never raises
    run.log_checkpoint(path, step=20000)                              # register only
    run.finish()                                                      # source=sdk runs

Zero-config discovery: inside a platform-dispatched job the env carries
GPUCTL_SERVER / GPUCTL_RUN_ID / GPUCTL_TOKEN and the SDK attaches automatically.
Outside the platform, run.init() self-registers a source=sdk run, or — with no
server configured — everything degrades silently to a local jsonl spool.
"""

from gpuctl._run import run

__version__ = "0.1.0"
__all__ = ["run"]
