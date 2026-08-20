"""Evaluate a GPUPlane MNIST checkpoint and emit the evaluation contract JSON."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="./data")
    ap.add_argument("--batch-size", type=int, default=512)
    # Kept as an explicit no-op selector so the executable matches the
    # analyze-results skill's documented `eval.py --suite heldout` contract.
    ap.add_argument("--suite", default="heldout")
    args = ap.parse_args()

    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    from torch.utils.data import DataLoader
    from torchvision import datasets, transforms

    started = time.monotonic()
    checkpoint_dir = Path(os.environ["GPUCTL_EVAL_CHECKPOINT"])
    checkpoint_file = checkpoint_dir / "model.pt" if checkpoint_dir.is_dir() else checkpoint_dir
    output = Path(
        os.environ.get("GPUCTL_EVAL_OUTPUT")
        or f"{os.environ['GPUCTL_EVAL_ID']}.result.json"
    )
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    model = nn.Sequential(
        nn.Flatten(),
        nn.Linear(28 * 28, 256), nn.ReLU(),
        nn.Linear(256, 128), nn.ReLU(),
        nn.Linear(128, 10),
    ).to(device)
    payload = torch.load(checkpoint_file, map_location=device, weights_only=True)
    model.load_state_dict(payload["model"])
    model.eval()

    transform = transforms.Compose([
        transforms.ToTensor(),
        transforms.Normalize((0.1307,), (0.3081,)),
    ])
    dataset = datasets.MNIST(args.data_dir, train=False, download=True, transform=transform)
    loader = DataLoader(dataset, batch_size=args.batch_size, num_workers=2)

    loss_sum = 0.0
    correct = 0
    total = 0
    with torch.no_grad():
        for images, labels in loader:
            images, labels = images.to(device), labels.to(device)
            logits = model(images)
            loss_sum += F.cross_entropy(logits, labels, reduction="sum").item()
            correct += (logits.argmax(1) == labels).sum().item()
            total += labels.numel()

    result = {
        "metrics": {
            "eval/loss": loss_sum / total,
            "eval/accuracy": correct / total,
        },
        "runtime_s": time.monotonic() - started,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result))
    print(json.dumps({**result, "checkpoint": str(checkpoint_file), "device": str(device)}), flush=True)


if __name__ == "__main__":
    main()
