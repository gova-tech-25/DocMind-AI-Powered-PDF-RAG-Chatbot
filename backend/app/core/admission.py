"""Streaming request limits and pre-parser upload admission.

Upload admission belongs to the matched route, including requests made directly
to the backend. The JSON guard never buffers or times response streaming.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import aclosing, asynccontextmanager, contextmanager
from threading import BoundedSemaphore

from anyio import CancelScope
from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from python_multipart.multipart import parse_options_header
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import Settings


def rejection(status: int, code: str, message: str, *, retry: bool = False) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message},
                         headers={"Retry-After": "1"} if retry else None)


def declared_length(scope: Scope) -> int | None:
    """Reject ambiguous framing even when a permissive ASGI caller supplies it."""
    headers: dict[bytes, list[bytes]] = {}
    for name, value in scope.get("headers", []):
        headers.setdefault(name.lower(), []).append(value)
    for name in (b"content-length", b"transfer-encoding", b"authorization", b"content-type"):
        if len(headers.get(name, [])) > 1:
            raise rejection(400, "invalid_headers", "Ambiguous request headers.")
    length = headers.get(b"content-length", [])
    transfer = headers.get(b"transfer-encoding", [])
    if transfer and (length or transfer[0].strip().lower() != b"chunked"):
        raise rejection(400, "invalid_headers", "Invalid request framing.")
    if not length:
        return None
    value = length[0].strip()
    if not value or len(value) > 20 or any(c < 48 or c > 57 for c in value):
        raise rejection(400, "invalid_headers", "Invalid Content-Length.")
    return int(value)


class BodyReader:
    """Count decoded ASGI body bytes, not declarations or response bytes."""

    def __init__(self, scope: Scope, receive: Receive, limit: int, timeout: float | None = None):
        self.receive = receive
        self.length = declared_length(scope)
        if self.length is not None and self.length > limit:
            raise rejection(413, "request_too_large", "The request body exceeds the configured limit.")
        self.limit = limit
        self.count = 0
        self.complete = False
        self.deadline = asyncio.get_running_loop().time() + timeout if timeout is not None else None

    async def __call__(self):
        if self.complete:
            return await self.receive()
        try:
            if self.deadline is None:
                event = await self.receive()
            else:
                async with asyncio.timeout_at(self.deadline):
                    event = await self.receive()
                if asyncio.get_running_loop().time() > self.deadline:
                    raise TimeoutError
        except TimeoutError:
            raise rejection(408, "body_timeout", "The upload body receive deadline expired.") from None
        if event["type"] == "http.request":
            self.count += len(event.get("body", b""))
            if self.count > self.limit:
                raise rejection(413, "request_too_large", "The request body exceeds the configured limit.")
            if self.length is not None and self.count > self.length:
                raise rejection(400, "invalid_body_length", "The body does not match Content-Length.")
            if not event.get("more_body", False):
                if self.length is not None and self.count != self.length:
                    raise rejection(400, "invalid_body_length", "The body does not match Content-Length.")
                self.complete = True
        return event


class StrictMultipartParser(MultiPartParser):
    """Require the closing delimiter and explicitly close incomplete file parts."""

    finished = False

    def on_end(self) -> None:
        self.finished = True

    def close_files(self) -> None:
        # Starlette's pinned parser tracks even files not yet in returned FormData.
        for file in self._files_to_close_on_error:
            file.close()

    async def parse(self):
        try:
            form = await super().parse()
            if not self.finished:
                raise MultiPartException("Incomplete multipart data.")
            return form
        except BaseException:
            self.close_files()
            raise


class UploadAdmission:
    def __init__(self, settings: Settings,
                 authorize: Callable[[Request], Awaitable[object]]):
        self.settings = settings
        self.authorize = authorize
        self._capacity = BoundedSemaphore(settings.upload_max_concurrent)
        self._owners = Counter()

    @contextmanager
    def claim(self):
        if not self._capacity.acquire(blocking=False):
            raise rejection(503, "upload_capacity", "Upload capacity is busy. Try again shortly.", retry=True)
        try:
            yield
        finally:
            self._capacity.release()

    @contextmanager
    def claim_owner(self, owner):
        if self._owners[owner] >= self.settings.upload_max_per_session:
            raise rejection(503, "upload_capacity", "Session upload capacity is busy.", retry=True)
        self._owners[owner] += 1
        try:
            yield
        finally:
            self._owners[owner] -= 1
            if not self._owners[owner]:
                del self._owners[owner]


class UploadRoute(APIRoute):
    async def authorize_upload(self, request: Request, admission: UploadAdmission):
        return await admission.authorize(request)

    @asynccontextmanager
    async def upload_scope(self, request, admission, owner, wire_bytes):
        yield request.receive

    def get_route_handler(self):
        original = super().get_route_handler()
        if "POST" not in self.methods or self.path.rsplit("/", 1)[-1] not in {"upload", "upload-multi"}:
            return original
        batch = self.path.endswith("/upload-multi")

        async def admitted(request: Request):
            admission: UploadAdmission = request.app.state.upload_admission
            settings = admission.settings
            limit = settings.batch_upload_body_bytes if batch else settings.single_upload_body_bytes
            # Header-only checks and authorization happen before any receive call.
            length = declared_length(request.scope)
            if length is not None and length > limit:
                raise rejection(413, "request_too_large", "The request body exceeds the configured limit.")
            with admission.claim():
                owner = await self.authorize_upload(request, admission)
                content_type, _ = parse_options_header(request.headers.get("content-type", ""))
                if content_type != b"multipart/form-data":
                    raise rejection(415, "unsupported_content_type", "Use multipart/form-data for PDF uploads.")
                async with self.upload_scope(request, admission, owner, limit if length is None else length) as receive:
                    request._receive = BodyReader(request.scope, receive, limit,
                                                  settings.upload_body_timeout_seconds)
                    parser = None
                    form = None
                    try:
                        async with aclosing(request.stream()) as stream:
                            parser = StrictMultipartParser(
                                request.headers, stream, max_files=settings.upload_max_files if batch else 1,
                                max_fields=settings.upload_max_fields, max_part_size=settings.upload_max_field_bytes,
                            )
                            form = await parser.parse()
                        # The same Request enters FastAPI; reuse its parsed form rather
                        # than buffering/replaying the body or parsing it a second time.
                        request._form = form
                        # Endpoint auth intentionally revalidates after a potentially
                        # slow body, preserving disabled-account rejection at processing.
                        return await original(request)
                    except MultiPartException:
                        raise rejection(400, "invalid_multipart", "Invalid or incomplete multipart upload.") from None
                    except ClientDisconnect:
                        raise rejection(400, "upload_disconnected", "The upload was disconnected.") from None
                    except RequestValidationError:
                        raise rejection(422, "invalid_upload_fields", "The required upload fields are invalid.") from None
                    finally:
                        with CancelScope(shield=True):
                            if parser is not None:
                                parser.close_files()
                            if form is not None:
                                await form.close()

        return admitted


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        root = scope.get("root_path", "")
        if root and (path == root or path.startswith(root + "/")):
            path = path[len(root):]
        prefix = self.settings.api_v1_prefix.rstrip("/")
        upload = scope["method"] == "POST" and path.rstrip("/") in {
            prefix + "/documents/upload", prefix + "/documents/upload-multi",
            prefix + "/session/documents/upload", prefix + "/session/documents/upload-multi",
        }
        if not (path == prefix or path.startswith(prefix + "/")) or upload:
            return await self.app(scope, receive, send)
        try:
            reader = BodyReader(scope, receive, self.settings.json_body_bytes)
        except HTTPException as exc:
            return await JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                                      headers=exc.headers)(scope, receive, send)
        return await self.app(scope, reader, send)
