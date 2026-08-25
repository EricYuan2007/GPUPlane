"""Server configuration: ~/.gpuctl/server.yaml + env overrides."""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

import yaml

from gpuctl_common.models import ServerConfig, TokenEntry

DEFAULT_CONFIG_PATH = "~/.gpuctl/server.yaml"


def load_config(path: str | None = None) -> ServerConfig:
    cfg_path = Path(path or os.environ.get("GPUCTL_SERVER_CONFIG", DEFAULT_CONFIG_PATH)).expanduser()
    if cfg_path.exists():
        data = yaml.safe_load(cfg_path.read_text()) or {}
        cfg = ServerConfig.model_validate(data)
    else:
        cfg = ServerConfig()
    # env overrides
    if os.environ.get("GPUCTL_HOST"):
        cfg.host = os.environ["GPUCTL_HOST"]
    if os.environ.get("GPUCTL_PORT"):
        cfg.port = int(os.environ["GPUCTL_PORT"])
    if not cfg.tokens:
        # first run: generate a dev admin token and persist config
        cfg.tokens = [TokenEntry(name="admin", token=secrets.token_urlsafe(24), scope="write")]
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(yaml.safe_dump(cfg.model_dump(mode="json"), allow_unicode=True, sort_keys=False))
    # Config contains bearer credentials. Tighten existing files too, not just
    # newly generated ones (best effort on platforms without POSIX modes).
    with contextlib.suppress(OSError):
        cfg_path.chmod(0o600)
    return cfg


def init_server_dir(cfg: ServerConfig) -> Path:
    data_dir = Path(cfg.data_dir).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir
