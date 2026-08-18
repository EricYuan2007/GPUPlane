"""v0.2 webhook push (notify.py) + CLI event-hook."""

from __future__ import annotations

import json
import sys

import httpx
import pytest

from gpuctl_common.enums import EventSeverity, EventType
from gpuctl_common.models import Event, WebhookConfig
from gpuctl_server import detector, notify
from gpuctl_server.db import Database
from gpuctl_server.pubsub import PubSub


@pytest.fixture()
def recorder(monkeypatch):
    """Capture outbound webhook requests via an httpx MockTransport."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(notify, "transport", httpx.MockTransport(handler))
    yield requests
    notify.configure([])


@pytest.fixture()
async def db(tmp_path):
    d = Database(tmp_path / "t.db")
    await d.connect()
    yield d
    await d.close()


def _ev(severity=EventSeverity.CRITICAL, type_=EventType.OOM, message="boom") -> Event:
    return Event(type=type_, severity=severity, run_id="run_1", job_id="job_1",
                 step=42, message=message)


# ---------------------------------------------------------------- filtering


async def test_severity_filter(recorder):
    notify.configure([WebhookConfig(url="http://ntfy.test/gpu", min_severity=EventSeverity.WARNING)])
    notify.notify_event(_ev(severity=EventSeverity.INFO))
    notify.notify_event(_ev(severity=EventSeverity.CRITICAL))
    await notify.drain()
    assert len(recorder) == 1


async def test_min_severity_info_sends_everything(recorder):
    notify.configure([WebhookConfig(url="http://ntfy.test/gpu", min_severity=EventSeverity.INFO)])
    notify.notify_event(_ev(severity=EventSeverity.INFO))
    await notify.drain()
    assert len(recorder) == 1


async def test_types_filter(recorder):
    notify.configure([WebhookConfig(url="http://ntfy.test/gpu", types=["LOSS_NAN"])])
    notify.notify_event(_ev(type_=EventType.OOM))
    notify.notify_event(_ev(type_=EventType.LOSS_NAN))
    await notify.drain()
    assert len(recorder) == 1


async def test_disabled_hook_not_used(recorder):
    notify.configure([WebhookConfig(url="http://ntfy.test/gpu", enabled=False)])
    notify.notify_event(_ev())
    await notify.drain()
    assert recorder == []


# ---------------------------------------------------------------- wire shapes


async def test_ntfy_request_shape(recorder):
    notify.configure([WebhookConfig(url="http://ntfy.test/gpu")])
    notify.notify_event(_ev())
    await notify.drain()
    (r,) = recorder
    assert r.method == "POST" and str(r.url) == "http://ntfy.test/gpu"
    assert r.headers["Priority"] == "5"          # CRITICAL
    assert "rotating_light" in r.headers["Tags"]
    assert "[CRITICAL]" in r.headers["Title"]
    body = r.content.decode()
    assert "boom" in body and "run=run_1" in body and "step=42" in body


async def test_bark_request_shape(recorder):
    notify.configure([WebhookConfig(url="http://bark.test/key", kind="bark")])
    notify.notify_event(_ev(severity=EventSeverity.WARNING, type_=EventType.LOSS_SPIKE))
    await notify.drain()
    (r,) = recorder
    payload = json.loads(r.content)
    assert payload["group"] == "GPUPlane"
    assert "LOSS_SPIKE" in payload["title"] and "boom" in payload["body"]


async def test_delivery_failure_is_best_effort(monkeypatch):
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(notify, "transport", httpx.MockTransport(boom))
    notify.configure([WebhookConfig(url="http://dead.test/x")])
    notify.notify_event(_ev())      # must not raise
    await notify.drain()            # ... and neither must draining
    notify.configure([])


# ---------------------------------------------------------------- emit integration


async def test_emit_pushes_to_webhook(db, recorder):
    notify.configure([WebhookConfig(url="http://ntfy.test/gpu")])
    await detector.emit(db, PubSub(), _ev())
    await notify.drain()
    assert len(recorder) == 1
    # ... and the event was still persisted + published as before
    rows = await db.fetchall("SELECT type FROM events")
    assert [r["type"] for r in rows] == [EventType.OOM.value]


# ---------------------------------------------------------------- CLI event-hook


def test_event_hook_spawns_with_env_and_stdin(tmp_path):
    from gpuctl_cli.main import run_event_hook

    out = tmp_path / "hook.log"
    script = (
        "import json, os, sys\n"
        f"f = open({str(out)!r}, 'a')\n"
        "f.write(os.environ['GPUCTL_EVENT_TYPE'] + '|' + os.environ['GPUCTL_EVENT_MESSAGE']"
        " + '|' + json.load(sys.stdin)['run_id'] + '\\n')\n"
        "f.close()\n"
    )
    events = [
        {"type": "RUN_FINISHED", "severity": "info", "message": "done", "run_id": "r1"},
        {"type": "OOM", "severity": "critical", "message": "boom", "run_id": "r2"},
    ]
    n = run_event_hook(events, [sys.executable, "-c", script])
    assert n == 2
    # hooks are fire-and-forget; wait for both children to append
    import time
    for _ in range(100):
        if out.exists() and len(out.read_text().strip().splitlines()) == 2:
            break
        time.sleep(0.05)
    lines = out.read_text().strip().splitlines()
    assert "RUN_FINISHED|done|r1" in lines
    assert "OOM|boom|r2" in lines
