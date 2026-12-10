"""Admission contracts with tiny bodies, retained temp handles and real ASGI I/O."""

import asyncio
from contextlib import asynccontextmanager
import json
import socket
from types import SimpleNamespace

from bson import ObjectId
from fastapi import APIRouter, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
import pytest
from starlette import formparsers
import uvicorn

from app.config import Settings, get_settings
from app.core.admission import RequestBodyLimitMiddleware, UploadAdmission, UploadRoute
from app.services.auth_service import decode_token
from app.services.document_service import document_service
from test_rag_pipeline import account, isolated_rag


PATH = "/api/v1/documents/upload"
AUTH = (b"authorization", b"Bearer good")
TYPE = (b"content-type", b"multipart/form-data; boundary=test")
FILE = b'Content-Disposition: form-data; name="file"; filename="synthetic.pdf"'
FILES = FILE.replace(b'name="file"', b'name="files"')
FIELD = b'Content-Disposition: form-data; name="field"'


def multipart(*parts):
    return b"".join(b"--test\r\n" + header + b"\r\n\r\n" + value + b"\r\n"
                    for header, value in parts) + b"--test--\r\n"


BODY = multipart((FILE, b"%PDF-synthetic"))


@pytest.mark.parametrize("timeout", [float("inf"), float("-inf"), float("nan"), 0, -1])
def test_body_deadline_configuration_is_finite_and_positive(timeout):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Settings(upload_body_timeout_seconds=timeout)


@pytest.fixture
def api(monkeypatch):
    settings = get_settings().model_copy(update={
        "single_upload_body_bytes": 1024, "batch_upload_body_bytes": 2048,
        "json_body_bytes": 64, "upload_max_field_bytes": 16,
        "upload_max_fields": 2, "upload_body_timeout_seconds": 3,
    })
    app = FastAPI()
    calls = {"auth": 0, "processed": 0, "fail": False}

    async def authorize(request):
        calls["auth"] += 1
        if request.headers.get("authorization") != "Bearer good":
            raise HTTPException(401, "Not authenticated")
        return object()

    app.state.upload_admission = UploadAdmission(settings, authorize)
    app.add_middleware(RequestBodyLimitMiddleware, settings=settings)
    router = APIRouter(route_class=UploadRoute)

    @router.post(PATH)
    async def single(file: UploadFile = File(...)):
        calls["processed"] += 1
        if calls["fail"]:
            raise RuntimeError("synthetic endpoint failure")
        return {"bytes": len(await file.read())}

    @router.post(PATH + "-multi")
    async def batch(files: list[UploadFile] = File(...)):
        calls["processed"] += 1
        return {"files": len(files)}

    @router.post("/api/v1/json")
    async def json_body(body: dict):
        return body

    @router.post("/api/v1/query/stream")
    async def sse(body: dict):
        async def events():
            yield b"data: first\n\n"
            released = asyncio.Event()
            asyncio.get_running_loop().call_later(0.02, released.set)
            await released.wait()
            yield b"data: complete\n\n"
        return StreamingResponse(events(), media_type="text/event-stream")

    app.include_router(router)
    files = []
    original = formparsers.SpooledTemporaryFile

    def spool(*args, **kwargs):
        file = original(*args, **kwargs)
        files.append(file)
        return file

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", spool)
    monkeypatch.setattr(formparsers.MultiPartParser, "spool_max_size", 8)
    yield SimpleNamespace(app=app, settings=settings, calls=calls, files=files)
    try:
        # Every scenario must return both slots, not merely leave one usable.
        with app.state.upload_admission.claim(), app.state.upload_admission.claim():
            pass
    finally:
        for file in files:
            file.close()


async def invoke(api, body=BODY, *, headers=None, path=PATH, method="POST", receive=None):
    messages = []
    reads = 0
    default = iter([{"type": "http.request", "body": body, "more_body": False}])

    async def read():
        nonlocal reads
        reads += 1
        if receive is not None:
            return await receive()
        try:
            return next(default)
        except StopIteration:
            await asyncio.Future()

    async def send(event):
        messages.append(event)

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
             "http_version": "1.1", "method": method, "scheme": "http", "path": path,
             "raw_path": path.encode(), "root_path": "", "query_string": b"",
             "headers": headers if headers is not None else [AUTH, TYPE],
             "client": ("127.0.0.1", 12345), "server": ("localhost", 80)}
    async with asyncio.timeout(5):
        await api.app(scope, read, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    data = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], data, reads, dict(start["headers"])


@pytest.mark.parametrize("auth", [None, b"Bearer invalid"])
async def test_unauthorized_does_not_consume_or_parse_body(api, auth):
    headers = [TYPE] + ([(b"authorization", auth)] if auth else [])
    status, _, reads, _ = await invoke(api, headers=headers)
    assert status == 401 and reads == 0
    assert not api.files and api.calls["processed"] == 0
    assert (await invoke(api))[0] == 200  # authentication failure released capacity


async def test_authenticated_upload_and_capacity_recovery(api):
    for _ in range(3):
        assert (await invoke(api))[0] == 200
    assert api.calls["processed"] == 3 and all(f.closed for f in api.files)


async def test_five_file_batch_is_accepted(api):
    result = await invoke(api, multipart(*[(FILES, b"%PDF-small")] * 5), path=PATH + "-multi")
    assert result[0] == 200 and json.loads(result[1])["files"] == 5
    assert all(f.closed for f in api.files)


async def test_declared_oversize_is_rejected_before_reads(api):
    result = await invoke(api, headers=[AUTH, TYPE, (b"content-length", b"1025")])
    assert result[0] == 413 and result[2] == 0
    assert not api.files and api.calls["processed"] == 0


@pytest.mark.parametrize("extra", [0, 1])
async def test_streamed_body_boundary_without_content_length(api, extra):
    api.settings.single_upload_body_bytes = len(BODY) - extra
    source = iter([{"type": "http.request", "body": BODY[:130], "more_body": True},
                   {"type": "http.request", "body": BODY[130:], "more_body": False}])

    async def receive():
        return next(source)

    status, _, _, _ = await invoke(api, receive=receive)
    assert status == (413 if extra else 200)
    assert api.calls["processed"] == (0 if extra else 1)
    assert all(f.closed for f in api.files)


@pytest.mark.parametrize("difference", [-1, 1])
async def test_incorrect_declared_body_size(api, difference):
    result = await invoke(api, headers=[AUTH, TYPE, (b"content-length", str(len(BODY) + difference).encode())])
    assert result[0] == 400 and api.calls["processed"] == 0
    assert all(f.closed for f in api.files)


@pytest.mark.parametrize("bad", [
    [(b"content-length", b"no")], [(b"content-length", b"-1")],
    [(b"content-length", b"")], [(b"content-length", b"1,1")],
    [(b"content-length", b"1"), (b"content-length", b"1")],
    [(b"content-length", b"1"), (b"content-length", b"2")],
    [(b"content-length", b"1"), (b"transfer-encoding", b"chunked")],
    [(b"transfer-encoding", b"gzip")], [(b"authorization", b"Bearer other")],
    [(b"content-type", b"application/json")],
])
async def test_ambiguous_headers_rejected_without_reads(api, bad):
    result = await invoke(api, headers=[AUTH, TYPE, *bad])
    assert result[0] == 400 and result[2] == 0
    assert api.calls["processed"] == 0 and not api.files


@pytest.mark.parametrize("path, body", [
    (PATH, multipart((FILE, b"a"), (FILE, b"b"))),
    (PATH + "-multi", multipart(*[(FILES, b"a")] * 6)),
    (PATH, multipart((FILE, b"a"), *[(FIELD, b"a")] * 3)),
    (PATH, multipart((FILE, b"a"), (FIELD, b"x" * 17))),
])
async def test_multipart_counts_and_field_size_before_processing(api, path, body):
    assert (await invoke(api, body, path=path))[0] == 400
    assert api.calls["processed"] == 0
    assert api.files and all(f.closed for f in api.files)


@pytest.mark.parametrize("content_type", [b"application/json", b"application/x-www-form-urlencoded", b"multipart/mixed"])
async def test_unsupported_upload_content_types(api, content_type):
    result = await invoke(api, headers=[AUTH, (b"content-type", content_type)])
    assert result[0] == 415 and result[2] == 0 and not api.files


@pytest.mark.parametrize("body", [b"", b"wrong boundary", b"--test\r\nMalformed\r\n\r\ndata",
                                       b"--test\r\n" + FILE + b"\r\n\r\npartial"])
async def test_malformed_and_truncated_forms_close_all_parts(api, body):
    result = await invoke(api, body)
    assert result[0] == 400 and api.calls["processed"] == 0
    assert all(f.closed for f in api.files)


@pytest.mark.parametrize("failure", ["disconnect", "timeout", "cancel"])
async def test_interruption_closes_files_and_releases_capacity(api, failure):
    waiting = asyncio.Event()
    first = True
    if failure == "timeout":
        api.settings.upload_body_timeout_seconds = 0.03

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"--test\r\n" + FILE + b"\r\n\r\npartial", "more_body": True}
        waiting.set()
        if failure == "disconnect":
            return {"type": "http.disconnect"}
        await asyncio.Future()

    task = asyncio.create_task(invoke(api, receive=receive))
    await asyncio.wait_for(waiting.wait(), 2)
    if failure == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert (await task)[0] == (408 if failure == "timeout" else 400)
    assert api.files and all(f.closed for f in api.files)
    assert api.calls["processed"] == 0
    assert (await invoke(api))[0] == 200


async def test_two_uploads_admitted_without_a_wait_queue(api):
    waiting = asyncio.Queue()
    release = asyncio.Event()

    async def receive():
        await waiting.put(True)
        await release.wait()
        return {"type": "http.request", "body": BODY, "more_body": False}

    tasks = [asyncio.create_task(invoke(api, receive=receive)) for _ in range(2)]
    try:
        for _ in tasks:
            await asyncio.wait_for(waiting.get(), 2)
        rejected = await invoke(api)
        assert rejected[0] == 503 and rejected[2] == 0 and rejected[3][b"retry-after"] == b"1"
        release.set()
        assert all(r[0] == 200 for r in await asyncio.gather(*tasks))
        assert (await invoke(api))[0] == 200
    finally:
        release.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_capacity_and_files_recover_after_unexpected_endpoint_error(api):
    api.calls["fail"] = True
    with pytest.raises(RuntimeError):
        await invoke(api)
    assert all(f.closed for f in api.files)
    api.calls["fail"] = False
    assert (await invoke(api))[0] == 200


async def test_upload_validation_does_not_echo_non_file_content(api):
    result = await invoke(api, multipart((b'Content-Disposition: form-data; name="file"', b"private-sample")))
    assert result[0] == 422 and b"private-sample" not in result[1]
    assert api.calls["processed"] == 0


@pytest.mark.parametrize("excess", [0, 1])
async def test_json_exact_limit_and_oversize(api, excess):
    body = json.dumps({"question": "x" * 10}).encode()
    api.settings.json_body_bytes = len(body) - excess
    result = await invoke(api, body, path="/api/v1/json", headers=[(b"content-type", b"application/json")])
    assert result[0] == (413 if excess else 200)


async def test_sse_response_outlives_upload_body_deadline(api):
    api.settings.upload_body_timeout_seconds = 0.001
    result = await invoke(api, b"{}", path="/api/v1/query/stream", headers=[(b"content-type", b"application/json")])
    assert result[0] == 200 and result[1] == b"data: first\n\ndata: complete\n\n"


@pytest.mark.parametrize("path, method", [(PATH + "/", "POST"), (PATH, "PUT"), (PATH + "-multi", "PUT")])
async def test_alternate_route_or_method_cannot_process_upload(api, path, method):
    result = await invoke(api, path=path, method=method, headers=[TYPE])
    assert result[0] in {307, 405}
    assert result[2] == 0 and not api.files and api.calls["processed"] == 0


def test_rejected_admission_has_no_document_vector_or_file_side_effects(isolated_rag, monkeypatch):
    http, db = isolated_rag
    headers, _ = account(http)
    settings = http.app.state.upload_admission.settings
    monkeypatch.setattr(settings, "single_upload_body_bytes", 1024)
    monkeypatch.setattr(settings, "batch_upload_body_bytes", 2048)
    before = db.documents.count_documents({})

    async def forbidden(*args, **kwargs):
        pytest.fail("Rejected admission reached document processing")

    monkeypatch.setattr(document_service, "upload_and_process", forbidden)
    from app.database import get_chroma_client
    def vector_count():
        client = get_chroma_client()
        return sum(client.get_collection(c.name).count() for c in client.list_collections())
    vectors = vector_count()
    for response in [
        http.post(PATH, files={"file": ("synthetic.pdf", b"%PDF-data")}),
        http.post(PATH, headers={**headers, "Content-Length": "1025"}, files={"file": ("synthetic.pdf", b"%PDF-data")}),
        http.post(PATH, headers={**headers, "Content-Type": "multipart/form-data; boundary=test"},
                  content=b"--test\r\n" + FILE + b"\r\n\r\npartial"),
        http.post(PATH + "-multi", headers=headers, files=[("files", ("synthetic.pdf", b"%PDF-data"))] * 6),
    ]:
        assert response.status_code in {400, 401, 413}
    assert db.documents.count_documents({}) == before and vector_count() == vectors
    assert not list(document_service.upload_dir.rglob("*.pdf"))
    assert not list(document_service.upload_dir.rglob("*.part"))


def test_disabled_account_is_rechecked_after_body_receive(isolated_rag):
    http, db = isolated_rag
    headers, token = account(http)
    user_id = ObjectId(decode_token(token)["sub"])

    async def run():
        first = True
        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": BODY[:20], "more_body": True}
            db.users.update_one({"_id": user_id}, {"$set": {"is_active": False}})
            return {"type": "http.request", "body": BODY[20:], "more_body": False}
        return await invoke(SimpleNamespace(app=http.app), headers=[
            (b"authorization", headers["Authorization"].encode()), TYPE,
        ], receive=receive)
    try:
        assert http.portal.call(run)[0] == 403
        assert db.documents.count_documents({"user_id": str(user_id)}) == 0
    finally:
        db.users.update_one({"_id": user_id}, {"$set": {"is_active": True}})


@asynccontextmanager
async def network_server(app):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    # Do not reconfigure process-global loggers used by credential-redaction tests.
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_config=None,
                                         log_level=None, access_log=True))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        async with asyncio.timeout(5):
            while not server.started:
                if task.done():
                    await task
                await asyncio.sleep(0.01)
        yield port
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        listener.close()


async def raw_request(port, headers, body=b""):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(b"POST " + PATH.encode() + b" HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n" + headers + b"\r\n" + body)
        await writer.drain()
        return await asyncio.wait_for(reader.read(), 3)
    finally:
        writer.close()
        await writer.wait_closed()


@pytest.mark.parametrize("scenario", ["unauthorized_expect", "declared_oversize", "chunked_oversize", "duplicate_length", "timeout", "valid_chunked"])
async def test_real_uvicorn_header_and_stream_admission(api, scenario):
    header = b"Content-Type: multipart/form-data; boundary=test\r\n"
    body = b""
    if scenario == "unauthorized_expect":
        header += b"Content-Length: 100\r\nExpect: 100-continue\r\n"
        expected = 401
    elif scenario == "declared_oversize":
        header += b"Content-Length: 1025\r\nAuthorization: Bearer good\r\n"
        expected = 413
    elif scenario == "duplicate_length":
        header += b"Content-Length: 1\r\nContent-Length: 2\r\n"
        expected = 400  # h11 rejects this before application dispatch
    else:
        header += b"Transfer-Encoding: chunked\r\nAuthorization: Bearer good\r\n"
        data = BODY if scenario == "valid_chunked" else b"--test\r\n" + FILE + b"\r\n\r\n" + b"x" * (1500 if scenario == "chunked_oversize" else 8)
        body = f"{len(data):x}\r\n".encode() + data + b"\r\n"
        if scenario != "timeout":
            body += b"0\r\n\r\n"
        else:
            api.settings.upload_body_timeout_seconds = 0.03
        expected = 200 if scenario == "valid_chunked" else 408 if scenario == "timeout" else 413
    async with network_server(api.app) as port:
        result = await raw_request(port, header, body)
    assert result.startswith(f"HTTP/1.1 {expected}".encode())
    assert b"100 Continue" not in result
    assert api.calls["processed"] == (1 if expected == 200 else 0)
    assert all(f.closed for f in api.files)


async def test_real_uvicorn_disconnect_closes_partial_spooled_file(api, monkeypatch):
    from app.core.admission import StrictMultipartParser
    opened, closed = asyncio.Event(), asyncio.Event()
    factory = formparsers.SpooledTemporaryFile
    close = StrictMultipartParser.close_files

    def create(*args, **kwargs):
        file = factory(*args, **kwargs)
        opened.set()
        return file

    def cleanup(parser):
        close(parser)
        closed.set()

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", create)
    monkeypatch.setattr(StrictMultipartParser, "close_files", cleanup)
    async with network_server(api.app) as port:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        data = b"--test\r\n" + FILE + b"\r\n\r\npartial"
        writer.write(b"POST " + PATH.encode() + b" HTTP/1.1\r\nHost: localhost\r\n"
                     b"Authorization: Bearer good\r\nTransfer-Encoding: chunked\r\n"
                     b"Content-Type: multipart/form-data; boundary=test\r\n\r\n" +
                     f"{len(data):x}\r\n".encode() + data + b"\r\n")
        await writer.drain()
        try:
            await asyncio.wait_for(opened.wait(), 2)
        finally:
            writer.close()
            await writer.wait_closed()
        await asyncio.wait_for(closed.wait(), 2)
    assert api.files and all(f.closed for f in api.files)
    assert api.calls["processed"] == 0
