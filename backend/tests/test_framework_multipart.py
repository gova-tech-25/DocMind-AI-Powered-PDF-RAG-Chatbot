"""Bounded contracts for the upgraded framework and multipart parser."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
import pytest
from starlette import formparsers
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect
from starlette.testclient import TestClient


def multipart(*parts):
    return b"".join(b"--test\r\n" + headers + b"\r\n\r\n" + data + b"\r\n"
                    for headers, data in parts) + b"--test--\r\n"


FILE = b'Content-Disposition: form-data; name="file"; filename="synthetic.pdf"'
FIELD = b'Content-Disposition: form-data; name="field"'
HEADERS = Headers({"content-type": "multipart/form-data; boundary=test"})


async def chunks(body):
    for offset in range(0, len(body), 19):
        yield body[offset:offset + 19]


@pytest.mark.parametrize("parts, limits", [
    ([(FILE, b"a"), (FILE, b"b")], {"max_files": 1}),
    ([(FIELD, b"a"), (FIELD, b"b")], {"max_fields": 1}),
    ([(FIELD, b"12345")], {"max_part_size": 4}),
])
async def test_multipart_limits(parts, limits):
    with pytest.raises(formparsers.MultiPartException):
        await formparsers.MultiPartParser(HEADERS, chunks(multipart(*parts)), **limits).parse()


@pytest.mark.parametrize("body, limits", [
    (b"a=1&b=2", {"max_fields": 1}),
    (b"a=12345", {"max_part_size": 4}),
])
async def test_urlencoded_limits_are_enforced(body, limits):
    with pytest.raises(formparsers.MultiPartException):
        await formparsers.FormParser(Headers(), chunks(body), **limits).parse()


async def test_urlencoded_semicolon_is_data_not_a_field_separator():
    form = await formparsers.FormParser(Headers(), chunks(b"a=one;admin=true&b=two")).parse()
    assert list(form.multi_items()) == [("a", "one;admin=true"), ("b", "two")]


@pytest.mark.parametrize("headers, body", [
    (Headers({"content-type": "multipart/form-data"}), b""),
    (HEADERS, multipart((b"Content-Disposition: form-data", b"a"))),
    (HEADERS, b"--test\r\nBroken header\r\n\r\na\r\n--test--\r\n"),
    (HEADERS, b"wrong-boundary\r\n"),
    (HEADERS, multipart((FILE + b"\r\nX-Large: " + b"x" * 4300, b"a"))),
    (HEADERS, multipart((FILE + b"".join(b"\r\nX-%d: a" % i for i in range(9)), b"a"))),
])
async def test_malformed_or_excessive_headers_are_rejected(headers, body):
    with pytest.raises(formparsers.MultiPartException):
        await formparsers.MultiPartParser(headers, chunks(body)).parse()


@pytest.fixture
def temporary_files(monkeypatch):
    files = []
    original = formparsers.SpooledTemporaryFile

    def track(*args, **kwargs):
        file = original(*args, **kwargs)
        files.append(file)
        return file

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", track)
    yield files
    for file in files:
        file.close()


@pytest.mark.parametrize("size, rolled", [(16, False), (65, True)])
async def test_spooling_is_not_a_file_size_limit(monkeypatch, temporary_files, size, rolled):
    monkeypatch.setattr(formparsers.MultiPartParser, "spool_max_size", 32)
    form = await formparsers.MultiPartParser(
        HEADERS, chunks(multipart((FILE, b"x" * size))), max_part_size=4,
    ).parse()
    try:
        assert await form["file"].read() == b"x" * size
        assert form["file"].file._rolled is rolled
    finally:
        await form.close()
    assert temporary_files and all(file.closed for file in temporary_files)


@pytest.mark.parametrize("failure", [ClientDisconnect, asyncio.CancelledError])
async def test_interrupted_stream_closes_temporary_files(temporary_files, failure):
    async def interrupted():
        yield b"--test\r\n" + FILE + b"\r\n\r\npartial"
        raise failure()

    with pytest.raises(failure):
        await formparsers.MultiPartParser(HEADERS, interrupted()).parse()
    assert temporary_files and all(file.closed for file in temporary_files)


async def test_parse_error_closes_previously_opened_files(temporary_files):
    body = multipart((FILE, b"a"), (FIELD, b"too large"))
    with pytest.raises(formparsers.MultiPartException):
        await formparsers.MultiPartParser(HEADERS, chunks(body), max_part_size=4).parse()
    assert temporary_files and all(file.closed for file in temporary_files)


def test_fastapi_lifespan_dependencies_upload_validation_cors_and_openapi():
    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("startup")
        yield
        events.append("shutdown")

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["https://example.test"], allow_methods=["POST"])

    def dependency():
        return "injected"

    @app.post("/upload")
    async def upload(file: UploadFile, value: str = Depends(dependency)):
        return {"filename": file.filename, "size": len(await file.read()), "dependency": value}

    @app.get("/failure")
    async def failure():
        raise HTTPException(409, "safe synthetic failure")

    with TestClient(app) as client:
        response = client.post("/upload", files={"file": ("synthetic.pdf", b"%PDF-test")},
                               data={"unexpected": "ignored"})
        assert response.json() == {"filename": "synthetic.pdf", "size": 9, "dependency": "injected"}
        assert client.post("/upload", json={}).status_code == 422
        assert client.get("/failure").status_code == 409
        preflight = client.options("/upload", headers={"Origin": "https://example.test",
                                                      "Access-Control-Request-Method": "POST"})
        assert preflight.headers["access-control-allow-origin"] == "https://example.test"
        assert "/upload" in client.get("/openapi.json").json()["paths"]
    assert events == ["startup", "shutdown"]
