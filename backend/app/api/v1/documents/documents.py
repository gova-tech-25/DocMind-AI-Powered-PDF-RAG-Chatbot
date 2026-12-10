"""Document API endpoints."""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from pymongo.errors import PyMongoError

from app.api.deps import get_user_document
from app.core.admission import UploadRoute
from app.core.exceptions import DocumentFailure
from app.core.security import get_current_user
from app.models import DocumentMeta, User
from app.schemas.document import (
    DocumentBatchItem,
    DocumentBatchResponse,
    DocumentListResponse,
    DocumentResponse,
    DocumentStatus,
    ReprocessResponse,
)
from app.services.document_service import document_service, safe_filename

router = APIRouter(route_class=UploadRoute)


def _http_failure(exc: DocumentFailure) -> HTTPException:
    return HTTPException(exc.status_code, detail={
        "code": exc.code, "message": exc.message, "document_id": exc.document_id, "status": exc.state,
    })


async def _upload(file: UploadFile, user: User) -> DocumentMeta:
    try:
        return await document_service.upload_and_process(file, user)
    except PyMongoError:
        raise DocumentFailure("storage_unconfirmed") from None
    except OSError:
        raise DocumentFailure("upload_failed") from None
    finally:
        await file.close()


@router.post("/upload", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(..., description="PDF file to upload"),
    current_user: User = Depends(get_current_user),
) -> DocumentResponse:
    try:
        return DocumentResponse.from_doc(await _upload(file, current_user))
    except DocumentFailure as exc:
        raise _http_failure(exc) from None


@router.post(
    "/upload-multi", response_model=DocumentBatchResponse, status_code=status.HTTP_201_CREATED,
    responses={207: {"model": DocumentBatchResponse, "description": "At least one file failed"}},
)
async def upload_multiple_documents(
    response: Response,
    files: List[UploadFile] = File(...),
    current_user: User = Depends(get_current_user),
) -> DocumentBatchResponse:
    """Process each PDF separately and return outcomes in request order."""
    outcomes = []
    for file in files:
        try:
            document = await _upload(file, current_user)
            outcomes.append(DocumentBatchItem(
                original_filename=document.original_filename, document_id=str(document.id),
                status=document.status, success=True,
            ))
        except DocumentFailure as exc:
            try:
                filename = safe_filename(file.filename)
            except DocumentFailure:
                filename = "Invalid filename"
            outcomes.append(DocumentBatchItem(
                original_filename=filename, document_id=exc.document_id, status=exc.state or "rejected",
                success=False, error_code=exc.code, error_message=exc.message,
            ))

    succeeded = sum(item.success for item in outcomes)
    failed = len(outcomes) - succeeded
    if failed:
        response.status_code = status.HTTP_207_MULTI_STATUS
    return DocumentBatchResponse(outcomes=outcomes, succeeded=succeeded, failed=failed)


@router.get("/", response_model=DocumentListResponse)
async def list_documents(
    current_user: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: Optional[DocumentStatus] = Query(None, description="Filter by document status"),
) -> DocumentListResponse:
    """List all documents for the current user."""
    documents, total = await document_service.get_user_documents(current_user, page, page_size, status)

    return DocumentListResponse(
        documents=[DocumentResponse.from_doc(doc) for doc in documents],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(
    document: DocumentMeta = Depends(get_user_document),
) -> DocumentResponse:
    """Get a specific document."""
    return DocumentResponse.from_doc(document)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_document(document: DocumentMeta = Depends(get_user_document)) -> None:
    try:
        await document_service.delete_document(document)
    except DocumentFailure as exc:
        raise _http_failure(exc) from None
    except PyMongoError:
        raise _http_failure(DocumentFailure("cleanup_failed", document_id=str(document.id))) from None


@router.post("/{document_id}/reprocess", response_model=ReprocessResponse)
async def reprocess_document(document: DocumentMeta = Depends(get_user_document)) -> ReprocessResponse:
    try:
        updated = await document_service.reprocess_document(document)
    except DocumentFailure as exc:
        raise _http_failure(exc) from None
    except PyMongoError:
        raise _http_failure(DocumentFailure("indexing_failed", document_id=str(document.id))) from None
    return ReprocessResponse(id=str(updated.id), status=updated.status, message="Document reprocessed and ready.")
