"""Exercise the supervised Linux subprocess using synthetic PDFs and controlled faults."""

import asyncio
from pathlib import Path
import sys
from time import monotonic

from fastapi import HTTPException
import pytest

from app.config import Settings
from app.core.exceptions import DocumentFailure
from app.services.pdf_parser import PDFParser
from test_anonymous_session_api import api, create, mutation_headers
from test_pdf_parser_migration import _document
from test_session_documents import BASE, pdf_api
from test_session_vector_index import add, docrow, fake_index, index_api, index_post, owner


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux parser containment")


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "synthetic.pdf"
    path.write_bytes(_document("first page", None, "third page"))
    return path


def parser(**limits):
    return PDFParser(Settings(secret_key="a" * 64, **limits))


def fault(monkeypatch, worker, pid_path, mode):
    # Use the real worker entry point and limits with a controlled, trusted
    # replacement for the PDF computation. No untrusted payload is executed.
    bootstrap = """
import os, pathlib, runpy, signal, sys, time
script, pidfile, mode, *arguments = sys.argv[1:]
main = runpy.run_path(script)["main"]

def computation(*limits):
    pathlib.Path(pidfile).write_text(str(os.getpid()))
    if mode == "cpu":
        while True:
            pass
    if mode == "memory":
        bytearray(128 * 1024**2)
    if mode == "crash":
        os.kill(os.getpid(), signal.SIGABRT)
    if mode == "protocol":
        print('[]', flush=True)
        return 0
    time.sleep(60)

main.__globals__["_parse"] = computation
os._exit(main(*map(int, arguments)))
"""
    command = worker._command

    def fault_command(text_limit=None):
        python, flags, script, *args = command(text_limit)
        return [python, flags, "-c", bootstrap, script, str(pid_path), mode, *args]

    monkeypatch.setattr(worker, "_command", fault_command)


def assert_reaped(pid_file):
    pid = int(pid_file.read_text())
    assert not Path(f"/proc/{pid}").exists(), f"Parser process {pid} is still present"


async def started(pid_file):
    deadline = monotonic() + 5
    while not pid_file.is_file() or not pid_file.stat().st_size:
        assert monotonic() < deadline, "Controlled parser did not start"
        await asyncio.sleep(.01)


def test_worker_returns_original_pages(source):
    assert parser().extract(lambda: source.open("rb")) == ([[0, "first page"], [2, "third page"]], 3)


@pytest.mark.parametrize("content,expected", [
    (b"", "empty_pdf"),
    (b"%PDF-1.7\\nmalformed synthetic input", "invalid_pdf"),
    (_document("private synthetic text", password="fixture"), "encrypted_pdf"),
])
def test_isolated_parser_sanitizes_input_failures(tmp_path, content, expected):
    path = tmp_path / "invalid.pdf"
    path.write_bytes(content)
    with pytest.raises(DocumentFailure) as error:
        parser().extract(lambda: path.open("rb"))
    assert error.value.code == expected
    assert "synthetic" not in str(error.value)


@pytest.mark.parametrize("limits,contents,code", [
    ({"pdf_parser_max_pages": 1}, _document("one", "two"), "pdf_page_limit"),
    ({"pdf_parser_max_output_bytes": 1024}, _document("printable text " * 150), "pdf_parser_limit"),
    ({"max_file_size_mb": 1}, b"%PDF-" + b" " * 1024**2, "pdf_parser_limit"),
])
def test_input_page_and_output_limits(tmp_path, limits, contents, code):
    path = tmp_path / "synthetic.pdf"
    path.write_bytes(contents)
    with pytest.raises(DocumentFailure) as error:
        parser(**limits).extract(lambda: path.open("rb"))
    assert error.value.code == code


@pytest.mark.parametrize("mode,limits,expected", [
    ("sleep", {"pdf_parser_timeout_seconds": 1}, "pdf_parser_timeout"),
    ("cpu", {"pdf_parser_cpu_seconds": 1}, "pdf_parser_limit"),
    ("memory", {"pdf_parser_memory_mib": 64}, "pdf_parser_limit"),
    ("crash", {}, "pdf_parser_unavailable"),
    ("protocol", {}, "pdf_parser_unavailable"),
])
def test_limits_and_failed_workers_are_reaped(source, tmp_path, monkeypatch, mode, limits, expected):
    worker = parser(**limits)
    pid_file = tmp_path / "worker.pid"
    fault(monkeypatch, worker, pid_file, mode)
    with pytest.raises(DocumentFailure) as error:
        worker.extract(lambda: source.open("rb"))
    assert error.value.code == expected
    assert_reaped(pid_file)


def test_cancelling_the_await_reaps_the_worker(source, tmp_path, monkeypatch):
    worker = parser()
    pid_file = tmp_path / "worker.pid"
    fault(monkeypatch, worker, pid_file, "sleep")

    async def exercise():
        task = asyncio.create_task(worker.extract_async(lambda: source.open("rb"), asyncio.Event()))
        try:
            await started(pid_file)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
        assert_reaped(pid_file)

    asyncio.run(exercise())


@pytest.mark.parametrize("event", ["disconnect", "expiry", "revoke"])
def test_inflight_parser_terminates_without_publishing(fake_index, tmp_path, monkeypatch, event):
    api, index = fake_index
    browser, token = create(api)
    identifier = add(api, browser)
    pid_file = tmp_path / "worker.pid"
    with monkeypatch.context() as patch:
        fault(patch, index._parser, pid_file, "sleep")

        async def exercise():
            identity = await owner(api, token)
            coordinator = api.app.state.session_operations
            disconnect = asyncio.Event()

            async def work():
                async with coordinator.register(identity) as operation:
                    return await index.index_document(operation, identifier, disconnect=disconnect.wait)

            task = asyncio.create_task(work())
            try:
                await started(pid_file)
                # Route through the same event loop while the parser is still stuck.
                async def liveness():
                    messages = []

                    async def send(message):
                        messages.append(message)

                    scope = {"type": "http", "http_version": "1.1", "method": "GET", "path": "/health",
                             "raw_path": b"/health", "root_path": "", "scheme": "https", "query_string": b"",
                             "headers": [], "server": ("testserver", 443), "client": ("127.0.0.1", 1234)}
                    await api.app(scope, asyncio.Event().wait, send)
                    return messages[0]["status"]

                assert await asyncio.wait_for(liveness(), 1) == 200
                assert not task.done()
                if event == "disconnect":
                    disconnect.set()
                elif event == "expiry":
                    api.clock.advance(3600)
                    await coordinator.poll()
                else:
                    await api.app.state.anonymous_sessions.revoke(token)
                with pytest.raises(HTTPException) as error:
                    await asyncio.wait_for(task, 3)
                assert error.value.status_code == (499 if event == "disconnect" else 401)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            assert coordinator.active_count == 0

        api.http.portal.call(exercise)
    assert_reaped(pid_file)
    row = docrow(api, identifier)
    assert (row["status"], row["chunk_count"]) == ("error" if event == "disconnect" else "processing", 0)
    assert not index._client.list_collections()
    if event == "disconnect":
        assert index_post(api, browser, identifier).json()["status"] == "ready"

def test_index_route_receives_disconnect_and_reaps_parser(fake_index, tmp_path, monkeypatch):
    api, index = fake_index
    browser, token = create(api)
    identifier = add(api, browser)
    pid_file = tmp_path / "worker.pid"
    fault(monkeypatch, index._parser, pid_file, "sleep")
    headers = [(name.lower().encode(), value.encode()) for name, value in mutation_headers(browser, token).items()]
    path = f"{BASE}/{identifier}/index"

    async def exercise():
        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "http.request", "body": b"", "more_body": False})
        messages = []

        async def send(message):
            messages.append(message)

        scope = {"type": "http", "http_version": "1.1", "method": "POST", "path": path,
                 "raw_path": path.encode(), "root_path": "", "scheme": "https", "query_string": b"",
                 "headers": headers, "server": ("testserver", 443), "client": ("127.0.0.1", 1234)}
        request = asyncio.create_task(api.app(scope, incoming.get, send))
        try:
            await started(pid_file)
            await incoming.put({"type": "http.disconnect"})
            await asyncio.wait_for(request, 3)
        finally:
            if not request.done():
                request.cancel()
                await asyncio.gather(request, return_exceptions=True)
        assert messages[0]["status"] == 499

    api.http.portal.call(exercise)
    assert_reaped(pid_file)
    assert docrow(api, identifier)["status"] == "error"
