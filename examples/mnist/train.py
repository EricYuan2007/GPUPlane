"""MNIST example: works bare (`python train.py`) and as a GPUPlane job.

- TensorBoard scalars under runs/ (picked up by the agent TB adapter);
- checkpoints under checkpoints/ (picked up by the checkpoint watcher);
- optional gpuctl-sdk telemetry (zero-config inside a dispatched job).
"""

from __future__ import annotations

import argparse
import os
import time
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--batch-size", type=int, default=128)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--data-dir", type=str, default="./data")
    ap.add_argument("--sleep", type=float, default=0.0, help="per-step sleep (smoke tests)")
    args = ap.parse_args()

    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    from torch.utils.data import DataLoader
    from torch.utils.tensorboard import SummaryWriter
    from torchvision import datasets, transforms

    run_id = ""
    try:
        from gpuctl import run
        run_id = run.init(
            project="examples",
            experiment="mnist",
            config={"epochs": args.epochs, "batch_size": args.batch_size, "lr": args.lr},
        ) or ""
    except ImportError:
        run = None

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"device: {device}", flush=True)

    tfm = transforms.Compose([transforms.ToTensor(),
                              transforms.Normalize((0.1307,), (0.3081,))])
    train_ds = datasets.MNIST(args.data_dir, train=True, download=True, transform=tfm)
    test_ds = datasets.MNIST(args.data_dir, train=False, download=True, transform=tfm)
    train_dl = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True, num_workers=2)
    test_dl = DataLoader(test_ds, batch_size=512, num_workers=2)

    model = nn.Sequential(
        nn.Flatten(),
        nn.Linear(28 * 28, 256), nn.ReLU(),
        nn.Linear(256, 128), nn.ReLU(),
        nn.Linear(128, 10),
    ).to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr)

    # Jobs share their working tree, so every mutable artifact must be scoped to
    # the injected run id.  A fixed `checkpoints/checkpoint-N` path lets a later
    # experiment overwrite an earlier run's supposedly immutable checkpoint.
    artifact_scope = run_id or f"local-{os.getpid()}-{int(time.time())}"
    ckpt_dir = Path("checkpoints") / artifact_scope
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    # Inside GPUPlane the SDK is the metric source.  Bare local runs still emit
    # TensorBoard.  Logging the same scalar through both sources duplicates one
    # semantic point at the same (metric, step).
    writer = None if run_id else SummaryWriter(log_dir=f"runs/{artifact_scope}")

    step = 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        for x, y in train_dl:
            x, y = x.to(device), y.to(device)
            logits = model(x)
            loss = F.cross_entropy(logits, y)
            opt.zero_grad()
            loss.backward()
            opt.step()
            step += 1
            if step % 20 == 0:
                if writer:
                    writer.add_scalar("train/loss", loss.item(), step)
                if run:
                    run.log({"train/loss": loss.item(), "lr": args.lr}, step=step, epoch=epoch)
            if args.sleep:
                time.sleep(args.sleep)

        model.eval()
        correct = total = 0
        val_loss = 0.0
        with torch.no_grad():
            for x, y in test_dl:
                x, y = x.to(device), y.to(device)
                logits = model(x)
                val_loss += F.cross_entropy(logits, y, reduction="sum").item()
                correct += (logits.argmax(1) == y).sum().item()
                total += y.numel()
        acc = correct / total
        if writer:
            writer.add_scalar("eval/accuracy", acc, step)
            writer.add_scalar("eval/loss", val_loss / total, step)
        if run:
            run.log({"eval/accuracy": acc, "eval/loss": val_loss / total}, step=step, epoch=epoch)
        print(f"epoch {epoch}: val_loss={val_loss / total:.4f} acc={acc:.4f}", flush=True)

        ckpt_path = ckpt_dir / f"checkpoint-{step}"
        ckpt_path.mkdir(exist_ok=True)
        torch.save({"model": model.state_dict(), "step": step, "epoch": epoch},
                   ckpt_path / "model.pt")
        if run:
            run.log_checkpoint(ckpt_path, step=step, epoch=epoch)

    if writer:
        writer.close()
    if run:
        run.finish("SUCCEEDED")


if __name__ == "__main__":
    main()
