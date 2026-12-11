"""Opt-in anonymous PDF endpoints, independent of account resources."""

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.core.admission import UploadRoute, rejection
from app.ownership import OwnerContext, not_found
from app.sessions.authorization import authorize_session_upload, require_session_owner
from app.sessions.repository import SessionStoreUnavailable
from app.sessions.pdf_storage import DOCUMENT_ID


class SessionUploadRoute(UploadRoute):
    async def authorize_upload(self, request, admission):
        await authorize_session_upload(request)


router = APIRouter(prefix="/session/documents", tags=["anonymous PDFs"], route_class=SessionUploadRoute)
index_router = APIRouter(prefix="/session/documents", tags=["anonymous PDFs"])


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


async def _upload(request, owner, files, *, partial):
    storage = _store(request)
    async with request.app.state.session_operations.register(owner) as operation:
        results = []
        for file in files:
            await operation.checkpoint()
            try:
                result = await storage.save(operation, file)
            except HTTPException as exc:
                if not partial or exc.status_code not in {400, 413, 415}:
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
    return (await _upload(request, owner, [file], partial=False))[0].document


@router.post("/upload-multi", response_model=list[BatchItem])
async def upload_multi(request: Request, files: list[UploadFile] = File(),
                       owner: OwnerContext = Depends(require_session_owner)):
    return await _upload(request, owner, files, partial=True)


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
    try:
        async with request.app.state.session_operations.register(owner) as operation:
            row = await request.app.state.session_index.index_document(operation, _identifier(identifier))
            await operation.checkpoint()
            return _view(row)
    except SessionStoreUnavailable:
        raise rejection(503, "index_unavailable", "Document indexing is temporarily unavailable.") from None
