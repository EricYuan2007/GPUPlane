"""Outbound webhook notifications (v0.2).

Every event passing through detector.emit() is eligible; per-hook filters
(min_severity / types) keep noise down. Delivery is fire-and-forget on the
server loop — a slow or dead webhook must never stall event handling, and a
failed push is logged, never raised.
"""

from __future__ import annotations

import asyncio
import logging

import httpx

from gpuctl_common.enums import EventSeverity
from gpuctl_common.models import Event, WebhookConfig

log = logging.getLogger("gpuctl.notify")

_hooks: list[WebhookConfig] = []
_pending: set[asyncio.Task[None]] = set()
transport: httpx.AsyncBaseTransport | None = None  # tests inject MockTransport

_SEV_ORDER = {EventSeverity.INFO: 0, EventSeverity.WARNING: 1, EventSeverity.CRITICAL: 2}
_NTFY_PRIORITY = {EventSeverity.INFO: "3", EventSeverity.WARNING: "4", EventSeverity.CRITICAL: "5"}
_NTFY_TAGS = {
    EventSeverity.INFO: "information_source",
    EventSeverity.WARNING: "warning",
    EventSeverity.CRITICAL: "rotating_light",
}

TIMEOUT_S = 5.0
MAX_PENDING = 100


def configure(hooks: list[WebhookConfig]) -> None:
    """Replace the active webhook set (server startup; tests)."""
    _hooks.clear()
    _hooks.extend(h for h in hooks if h.enabled)


def notify_event(event: Event) -> None:
    """Schedule best-effort delivery to every matching hook. Never raises."""
    if not _hooks:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    for hook in _hooks:
        if _matches(hook, event):
            if len(_pending) >= MAX_PENDING:
                log.warning("webhook queue full (%d); dropping %s", MAX_PENDING, event.type)
                return
            task = loop.create_task(_deliver(hook, event))
            _pending.add(task)
            task.add_done_callback(_pending.discard)


async def drain() -> None:
    """Await in-flight deliveries (server shutdown, tests)."""
    if _pending:
        await asyncio.gather(*list(_pending), return_exceptions=True)


def _matches(hook: WebhookConfig, event: Event) -> bool:
    if _SEV_ORDER[event.severity] < _SEV_ORDER[hook.min_severity]:
        return False
    return not (hook.types and event.type.value not in hook.types)


def _format(event: Event) -> tuple[str, str]:
    title = f"[{event.severity.upper()}] {event.type}"
    refs = []
    if event.run_id:
        refs.append(f"run={event.run_id}")
    if event.job_id:
        refs.append(f"job={event.job_id}")
    if event.node_id:
        refs.append(f"node={event.node_id}")
    if event.step is not None:
        refs.append(f"step={event.step}")
    body = event.message
    if refs:
        body += "\n" + " ".join(refs)
    return title, body


def _ascii(s: str) -> str:
    """ntfy headers are ASCII-only; non-ASCII chars become '?'."""
    return "".join(c if ord(c) < 128 else "?" for c in s)


async def _deliver(hook: WebhookConfig, event: Event) -> None:
    title, body = _format(event)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport) as client:
            if hook.kind == "bark":
                r = await client.post(hook.url, json={
                    "title": title, "body": body, "group": "GPUPlane"})
            else:  # ntfy: message in the body, metadata in headers
                r = await client.post(hook.url, content=body.encode(), headers={
                    "Title": _ascii(title),
                    "Priority": _NTFY_PRIORITY[event.severity],
                    "Tags": _NTFY_TAGS[event.severity]})
            if r.status_code >= 400:
                log.warning("webhook %s -> HTTP %s", hook.url, r.status_code)
    except Exception as e:  # noqa: BLE001  (push is best-effort by design)
        log.warning("webhook %s delivery failed: %s", hook.url, e)
