"""Agent configuration: ~/.gpuctl/agent.yaml + env overrides."""

from __future__ import annotations

import contextlib
import os
import socket
from pathlib import Path

import yaml

from gpuctl_common.models import AgentConfig

DEFAULT_CONFIG_PATH = "~/.gpuctl/agent.yaml"


def load_config(path: str | None = None) -> AgentConfig:
    cfg_path = Path(path or os.environ.get("GPUCTL_AGENT_CONFIG", DEFAULT_CONFIG_PATH)).expanduser()
    if cfg_path.exists():
        data = yaml.safe_load(cfg_path.read_text()) or {}
        cfg = AgentConfig.model_validate(data)
    else:
        cfg = AgentConfig()
    if os.environ.get("GPUCTL_SERVER_URL"):
        cfg.server_url = os.environ["GPUCTL_SERVER_URL"]
    if os.environ.get("GPUCTL_TOKEN"):
        cfg.token = os.environ["GPUCTL_TOKEN"]
    if not cfg.node_name:
        cfg.node_name = socket.gethostname() or "node"
    cfg.data_dir = str(Path(cfg.data_dir).expanduser())
    cfg.jobs_dir = str(Path(cfg.jobs_dir).expanduser())
    Path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
    Path(cfg.jobs_dir).mkdir(parents=True, exist_ok=True)
    if cfg_path.exists():
        with contextlib.suppress(OSError):
            cfg_path.chmod(0o600)
    return cfg


def http_base(ws_url: str) -> str:
    """Derive http(s) base url from the ws(s) server url."""
    if ws_url.startswith("wss://"):
        return "https://" + ws_url[6:]
    if ws_url.startswith("ws://"):
        return "http://" + ws_url[5:]
    return ws_url
