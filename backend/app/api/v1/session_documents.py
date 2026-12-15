"""Opt-in anonymous PDF endpoints, independent of account resources."""

import asyncio
from contextlib import asynccontextmanager
from tempfile import gettempdir
from urllib.parse import quote

from anyio import CancelScope, create_task_group
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel

from app.core.admission import UploadRoute, rejection
from app.ownership import OwnerContext, denied, not_found
from app.research.runtime import observed_route, report_admitted, report_rejection
from app.sessions.authorization import authorize_session_upload, require_session_owner
from app.sessions.quotas import QuotaExceeded
from app.sessions.repository import SessionStoreUnavailable
from app.sessions.pdf_storage import DOCUMENT_ID


class SessionUploadRoute(UploadRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        if "POST" in self.methods and self.path.rsplit("/", 1)[-1] in {"upload", "upload-multi"}:
            return observed_route(original, "upload")
        return original

    async def authorize_upload(self, request, admission):
        return await authorize_session_upload(request)

    @asynccontextmanager
    async def upload_scope(self, request, admission, owner, wire_bytes):
        disk = request.app.state.resource_admission.disk
        read = request.receive
        with admission.claim_owner(owner.owner_id), disk.reserve(gettempdir(), wire_bytes):
            report_admitted()
            async with request.app.state.session_operations.register(owner) as operation:
                request.state.upload_operation = operation

                async def receive():
                    with CancelScope() as scope:
                        async with create_task_group() as watchers:
                            async def stop():
                                await operation.cancelled.wait()
                                scope.cancel()

                            watchers.start_soon(stop)
                            try:
                                return await read()
                            finally:
                                watchers.cancel_scope.cancel()
                    raise denied()

                yield receive


class SessionIndexRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def admit(request):
            with request.app.state.resource_admission.index_request():
                report_admitted()
                return await original(request)

        return observed_route(admit, "index")


router = APIRouter(prefix="/session/documents", tags=["anonymous PDFs"], route_class=SessionUploadRoute)
index_router = APIRouter(prefix="/session/documents", tags=["anonymous PDFs"], route_class=SessionIndexRoute)


class DocumentView(BaseModel):
    id: str
    filename: str
    file_size: int
    status: str
    page_count: int
    chunk_count: int
    created_at: int
    updated_at: int


class BatchItem(BaseModel):
    document: DocumentView | None = None
    error: str | None = None


def _view(row):
    return DocumentView.model_validate(row)


def _store(request):
    return request.app.state.session_pdfs


async def _upload(request, files, *, partial):
    storage = _store(request)
    operation = request.state.upload_operation
    results = []
    for file in files:
        await operation.checkpoint()
        try:
            result = await storage.save(operation, file)
        except HTTPException as exc:
            report_rejection(exc)
            if not partial or (not isinstance(exc, QuotaExceeded) and exc.status_code not in {400, 413, 415}):
                raise
            results.append(BatchItem(error=exc.detail["code"]))
        except SessionStoreUnavailable:
            raise rejection(503, "pdf_storage_unavailable", "PDF storage is temporarily unavailable.") from None
        else:
            results.append(BatchItem(document=_view(result)))
    await operation.checkpoint()
    return results


@router.post("/upload", status_code=201, response_model=DocumentView)
async def upload(request: Request, file: UploadFile = File(),
                 owner: OwnerContext = Depends(require_session_owner)):
    return (await _upload(request, [file], partial=False))[0].document


@router.post("/upload-multi", response_model=list[BatchItem])
async def upload_multi(request: Request, files: list[UploadFile] = File(),
                       owner: OwnerContext = Depends(require_session_owner)):
    return await _upload(request, files, partial=True)


@router.get("", response_model=list[DocumentView])
async def list_documents(request: Request, after: str | None = Query(None, pattern=r"^doc_[0-9a-f]{32}$"),
                         limit: int = Query(25, ge=1, le=100),
                         owner: OwnerContext = Depends(require_session_owner)):
    try:
        rows = await _store(request).documents.list_page(owner, after=after, limit=limit)
    except SessionStoreUnavailable:
        raise rejection(503, "pdf_storage_unavailable", "PDF storage is temporarily unavailable.") from None
    return [_view(row) for row in rows]


def _identifier(identifier):
    if not DOCUMENT_ID.fullmatch(identifier):
        raise not_found()
    return identifier


@router.get("/{identifier}", response_model=DocumentView)
async def get_document(request: Request, identifier: str,
                       owner: OwnerContext = Depends(require_session_owner)):
    try:
        return _view(await _store(request).documents.get(owner, _identifier(identifier)))
    except SessionStoreUnavailable:
        raise rejection(503, "pdf_storage_unavailable", "PDF storage is temporarily unavailable.") from None


class PDFResponse(Response):
    """Acquire authorization and the file operation slot before sending headers."""

    media_type = "application/pdf"

    def __init__(self, request, owner, identifier):
        super().__init__()
        self.request = request
        self.owner = owner
        self.identifier = identifier

    async def __call__(self, scope, receive, send):
        storage = _store(self.request)
        started = False

        async def track_start(event):
            nonlocal started
            if event["type"] == "http.response.start":
                started = True
            await send(event)

        try:
            async with self.request.app.state.session_operations.register(self.owner) as operation:
                await storage.documents.get(operation.owner, self.identifier)
                with storage.claim(self.identifier):
                    row = await storage.documents.get(await operation.checkpoint(), self.identifier)
                    if row["status"] not in {"processing", "ready"} or row["file_size"] <= 0:
                        raise not_found()
                    first = await storage.chunk(operation, row, 0)
                    if not first.startswith(b"%PDF-"):
                        raise not_found()

                    async def stream():
                        data = first
                        offset = 0
                        while data:
                            await operation.checkpoint()
                            yield data
                            offset += len(data)
                            if offset >= row["file_size"]:
                                break
                            data = await storage.chunk(operation, row, offset)

                    headers = {
                        "Content-Disposition": "attachment; filename=download.pdf; filename*=UTF-8''" + quote(row["filename"], safe=""),
                        "Content-Length": str(row["file_size"]),
                        "X-Content-Type-Options": "nosniff",
                        "Cache-Control": "no-store",
                        "Accept-Ranges": "none",
                    }
                    await StreamingResponse(stream(), media_type=self.media_type,
                                            headers=headers)(scope, receive, track_start)
        except (HTTPException, SessionStoreUnavailable) as exc:
            if started:
                # Headers already sent. An incomplete Content-Length makes the
                # interrupted transfer fail; never append a JSON error to PDF bytes.
                raise RuntimeError("Protected PDF transfer interrupted") from None
            if isinstance(exc, SessionStoreUnavailable):
                exc = rejection(503, "pdf_storage_unavailable", "PDF storage is temporarily unavailable.")
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                               headers=exc.headers)(scope, receive, send)


@router.get("/{identifier}/content", status_code=200, response_class=PDFResponse,
            responses={200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}})
async def get_content(request: Request, identifier: str, owner: OwnerContext = Depends(require_session_owner)):
    return PDFResponse(request, owner, _identifier(identifier))


@router.delete("/{identifier}", status_code=204, response_class=Response)
async def delete_document(request: Request, identifier: str,
                          owner: OwnerContext = Depends(require_session_owner)):
    try:
        index = getattr(request.app.state, "session_index", None)
        async with request.app.state.session_operations.register(owner) as operation:
            if index is None:
                await _store(request).delete(operation, _identifier(identifier))
            else:
                await _store(request).delete(operation, _identifier(identifier), vector_cleanup=index.delete_vectors)
    except SessionStoreUnavailable:
        raise rejection(503, "pdf_storage_unavailable", "PDF storage is temporarily unavailable.") from None
    return Response(status_code=204)


@index_router.post("/{identifier}/index", response_model=DocumentView)
async def index_document(request: Request, identifier: str,
                         owner: OwnerContext = Depends(require_session_owner)):
    async def wait_for_disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    try:
        async with request.app.state.session_operations.register(owner) as operation:
            index = request.app.state.session_index
            work = asyncio.create_task(index.index_document(operation, _identifier(identifier)))
            disconnect = asyncio.create_task(wait_for_disconnect())
            try:
                done, _ = await asyncio.wait((work, disconnect), return_when=asyncio.FIRST_COMPLETED)
                if disconnect in done:
                    disconnect.result()
                    raise rejection(499, "pdf_parser_cancelled", "Document indexing was cancelled.")
                row = work.result()
            finally:
                disconnect.cancel()
                if not work.done():
                    work.cancel()
                with CancelScope(shield=True):
                    joined = asyncio.gather(work, disconnect, return_exceptions=True)
                    cancelled = None
                    while not joined.done():
                        try:
                            await asyncio.shield(joined)
                        except asyncio.CancelledError as exc:
                            if cancelled is None:
                                cancelled = exc
                    if cancelled is not None:
                        raise cancelled
            await operation.checkpoint()
            return _view(row)
    except SessionStoreUnavailable:
        raise rejection(503, "index_unavailable", "Document indexing is temporarily unavailable.") from None
