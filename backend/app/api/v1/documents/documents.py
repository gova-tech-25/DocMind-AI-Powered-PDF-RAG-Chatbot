"""Document API endpoints."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse
from fastapi.responses import Response

from app.api.deps import get_pagination, get_user_document
from app.core.security import get_current_user
from app.models import DocumentMeta, DocumentStatus, User
from app.schemas.document import DocumentListResponse, DocumentResponse, ReprocessResponse
from app.services import document_service

router = APIRouter()


@router.post("/upload", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(..., description="PDF file to upload"),
    current_user: User = Depends(get_current_user),
) -> DocumentResponse:
    """Upload a PDF document."""
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .pdf files are supported. Please remove your file and try again.",
        )

    try:
        # Create temporary file for upload
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / file.filename
            with open(file_path, "wb") as buffer:
                while chunk := await file.read(8192):
                    buffer.write(chunk)

            document = await document_service.upload_and_process(file, current_user)
            return DocumentResponse(
                id=str(document.id),
                user_id=document.user_id,
                filename=document.filename,
                original_filename=document.original_filename,
                file_size=document.file_size,
                page_count=document.page_count,
                chunk_count=document.chunk_count,
                mime_type=document.mime_type,
                storage_path=document.storage_path,
                vectorstore_collection=document.vectorstore_collection,
                status=document.status,
                error_message=document.error_message,
                created_at=document.created_at,
                processed_at=document.processed_at,
            )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to upload document: {str(e)}",
        )


@router.post("/uploads", response_model=List[DocumentResponse])
async def upload_multiple_documents(
    files: List[UploadFile] = File(...),
    current_user: User = Depends(get_current_user),
) -> List[DocumentResponse]:
    """Upload multiple PDF documents."""
    results = []
    errors = []

    for file in files:
        try:
            if not file.filename.lower().endswith(".pdf"):
                raise ValueError(f"Only .pdf files are supported. Please remove '{file.filename}' and try again.")

            document = await document_service.upload_and_process(file, current_user)
            results.append(
                DocumentResponse(
                    id=str(document.id),
                    user_id=document.user_id,
                    filename=document.filename,
                    original_filename=document.original_filename,
                    file_size=document.file_size,
                    page_count=document.page_count,
                    chunk_count=document.chunk_count,
                    mime_type=document.mime_type,
                    storage_path=document.storage_path,
                    vectorstore_collection=document.vectorstore_collection,
                    status=document.status,
                    error_message=document.error_message,
                    created_at=document.created_at,
                    processed_at=document.processed_at,
                )
            )
        except Exception as e:
            errors.append(f"{file.filename}: {str(e)}")

    if errors:
        return JSONResponse(
            content={
                "results": results,
                "errors": errors,
                "message": f"Processed {len(results)} files successfully. Failed: {len(errors)} files.",
            },
            status_code=status.HTTP_207_MULTI_STATUS,
        )

    return results


@router.get("/", response_model=DocumentListResponse)
async def list_documents(
    current_user: User = Depends(get_current_user),
    pagination: tuple[int, int] = Depends(get_pagination),
    status: Optional[DocumentStatus] = Query(None, description="Filter by document status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> DocumentListResponse:
    """List all documents for the current user."""
    skip, page_size_val = pagination
    page = (skip // page_size_val) + 1

    documents, total = await document_service.get_user_documents(current_user, page, page_size_val, status)

    return DocumentListResponse(
        documents=[
            DocumentResponse(
                id=str(doc.id),
                user_id=doc.user_id,
                filename=doc.filename,
                original_filename=doc.original_filename,
                file_size=doc.file_size,
                page_count=doc.page_count,
                chunk_count=doc.chunk_count,
                mime_type=doc.mime_type,
                storage_path=doc.storage_path,
                vectorstore_collection=doc.vectorstore_collection,
                status=doc.status,
                error_message=doc.error_message,
                created_at=doc.created_at,
                processed_at=doc.processed_at,
            )
            for doc in documents
        ],
        total=total,
        page=page,
        page_size=page_size_val,
    )


@router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(
    document: DocumentMeta = Depends(get_user_document),
) -> DocumentResponse:
    """Get a specific document."""
    return DocumentResponse(
        id=str(document.id),
        user_id=document.user_id,
        filename=document.filename,
        original_filename=document.original_filename,
        file_size=document.file_size,
        page_count=document.page_count,
        chunk_count=document.chunk_count,
        mime_type=document.mime_type,
        storage_path=document.storage_path,
        vectorstore_collection=document.vectorstore_collection,
        status=document.status,
        error_message=document.error_message,
        created_at=document.created_at,
        processed_at=document.processed_at,
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document: DocumentMeta = Depends(get_user_document),
) -> None:
    """Delete a document."""
    from pathlib import Path

    # Delete file from disk if it exists
    file_path = Path(document.storage_path)
    if file_path.exists():
        file_path.unlink()

    # Delete from vector store
    from app.services import vector_service
    from app.services.rag_service import get_embeddings

    embeddings = get_embeddings()
    vectorstore = vector_service.load_vectorstore(document.user_id, embeddings)
    if vectorstore:
        # Remove vector store collection
        vector_service.delete_vectorstore(document.user_id)

    # Delete from MongoDB
    await document.delete()


@router.post("/{document_id}/reprocess", response_model=ReprocessResponse)
async def reprocess_document(
    document: DocumentMeta = Depends(get_user_document),
    current_user: User = Depends(get_current_user),
) -> ReprocessResponse:
    """Reprocess a document (e.g., after fixing errors)."""
    try:
        updated_document = await document_service.reprocess_document(document, current_user)
        return ReprocessResponse(
            id=str(updated_document.id),
            status=updated_document.status,
            message=f"Document reprocessing started. Status: {updated_document.status}",
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to reprocess document: {str(e)}",
        )