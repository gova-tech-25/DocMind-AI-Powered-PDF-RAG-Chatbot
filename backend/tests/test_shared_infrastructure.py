"""Regression coverage for the shared HTTP transport and import boundaries."""

from contextlib import aclosing
import json
from pathlib import Path
import subprocess
import sys

import anyio
import pytest

from app.core.sse import QueryStreamingResponse


@pytest.mark.parametrize("module", [
    "app.core.sse",
    "app.core.admission",
    "app.core.filenames",
    "app.sessions.authorization",
    "app.api.v1.session_query",
    "app.api.v1.session_documents",
])
def test_shared_and_anonymous_modules_do_not_import_account_dependencies(module):
    """Check the entire import graph in a new interpreter without loaded modules."""
    script = """
import importlib
import importlib.abc
import sys
blocked = (
    "app.api.v1.query", "app.api.v1.auth", "app.core.security",
    "app.database", "app.models", "app.services.auth_service",
    "app.services.document_service", "beanie", "pymongo", "jose",
)
class NoAccountImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == prefix or fullname.startswith(prefix + ".") for prefix in blocked):
            raise AssertionError("unexpected import: " + fullname)
sys.meta_path.insert(0, NoAccountImports())
importlib.import_module(sys.argv[1])
"""
    p = subprocess.run(
        [sys.executable, "-c", script, module],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=20,
    )
    assert p.returncode == 0, p.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["preparation", "generation", "delivery"])
async def test_disconnect_cancels_each_stream_phase_and_finalizes_provider(phase):
    blocked = anyio.Event()
    provider_closed = anyio.Event()
    delivered = []

    async def provider():
        try:
            if phase == "preparation":
                blocked.set()
                await anyio.sleep_forever()
            yield b"data: start\n\n"
            if phase == "generation":
                blocked.set()
                await anyio.sleep_forever()
            yield b"data: complete\n\n"
        finally:
            if phase == "delivery":
                # This await can only complete if the transport shields aclose
                # after cancelling the blocked send.
                await anyio.sleep(0)
            provider_closed.set()

    async def body():
        async with aclosing(provider()) as source:
            async for event in source:
                yield event

    async def receive():
        await blocked.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message.get("body") == b"data: start\n\n" and phase == "delivery":
            blocked.set()
            await anyio.sleep_forever()
        delivered.append(message)

    with anyio.fail_after(2):
        await QueryStreamingResponse(body(), media_type="text/event-stream")(
            {"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send,
        )

    assert provider_closed.is_set()
    assert [m.get("body") for m in delivered if m["type"] == "http.response.body"] == (
        [b"data: start\n\n"] if phase == "generation" else []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["complete", "error"])
async def test_shared_transport_preserves_frame_and_terminal_order(terminal):
    request_id = "test-stream"
    frames = [dict(type=kind, request_id=request_id) for kind in ("start", "delta", terminal)]
    receive_closed = anyio.Event()
    sent = []

    async def body():
        for event in frames:
            yield "data: " + json.dumps(event) + "\n\n"

    async def receive():
        try:
            await anyio.sleep_forever()
        finally:
            receive_closed.set()

    async def send(message):
        # Let the disconnect monitor enter its wait before the final send.
        await anyio.sleep(0)
        sent.append(message)

    with anyio.fail_after(2):
        await QueryStreamingResponse(
            body(), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert receive_closed.is_set()
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 200
    headers = dict(sent[0]["headers"])
    assert headers[b"content-type"].startswith(b"text/event-stream")
    assert headers[b"cache-control"] == b"no-store"
    assert headers[b"x-accel-buffering"] == b"no"
    assert [json.loads(event["body"][6:]) for event in sent[1:-1]] == frames
    assert sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}
