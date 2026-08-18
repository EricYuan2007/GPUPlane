"""CLI client: server URL + token resolution and a thin httpx wrapper.

Resolution order: --server/--token flags (env GPUCTL_SERVER / GPUCTL_TOKEN)
-> ~/.gpuctl/cli.yaml -> the admin token in ~/.gpuctl/server/server.yaml
(same-box convenience) -> http://127.0.0.1:8600.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import yaml

CLI_CONFIG = "~/.gpuctl/cli.yaml"
SERVER_CONFIG = "~/.gpuctl/server.yaml"


def resolve(server: str | None, token: str | None) -> tuple[str, str]:
    srv = server or os.environ.get("GPUCTL_SERVER") or ""
    tok = token or os.environ.get("GPUCTL_TOKEN") or ""
    cfg_path = Path(CLI_CONFIG).expanduser()
    if cfg_path.exists() and (not srv or not tok):
        data = yaml.safe_load(cfg_path.read_text()) or {}
        srv = srv or data.get("server", "")
        tok = tok or data.get("token", "")
    if not tok:
        sc = Path(SERVER_CONFIG).expanduser()
        if sc.exists():
            data = yaml.safe_load(sc.read_text()) or {}
            for t in data.get("tokens", []):
                if t.get("scope") == "write":
                    tok = t.get("token", "")
                    break
    if srv.startswith("wss://"):
        srv = "https://" + srv[6:]
    elif srv.startswith("ws://"):
        srv = "http://" + srv[5:]
    return (srv or "http://127.0.0.1:8600").rstrip("/"), tok


class Client:
    def __init__(self, server: str, token: str):
        self.base = server
        self.token = token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def req(self, method: str, path: str, **kw) -> Any:
        with httpx.Client(base_url=self.base, timeout=15.0, headers=self._headers()) as c:
            r = c.request(method, f"/api/v1{path}", **kw)
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
                raise SystemExit(f"error {r.status_code}: {err.get('code')} — {err.get('message')}")
            except json.JSONDecodeError:
                raise SystemExit(f"error {r.status_code}: {r.text[:200]}") from None
        return r.json() if r.content else None

    def get(self, path: str, **kw) -> Any:
        return self.req("GET", path, **kw)

    def post(self, path: str, **kw) -> Any:
        return self.req("POST", path, **kw)

    def stream_sse(self, path: str):
        """Yield decoded SSE data payloads (parsed JSON when possible)."""
        with httpx.Client(base_url=self.base, timeout=None,
                          headers=self._headers()) as c, c.stream("GET", f"/api/v1{path}") as r:
            if r.status_code >= 400:
                raise SystemExit(f"error {r.status_code}: {r.read()[:200]!r}")
            for line in r.iter_lines():
                if not line.startswith("data: "):
                    continue
                payload = line[6:]
                try:
                    yield json.loads(payload)
                except json.JSONDecodeError:
                    yield payload
