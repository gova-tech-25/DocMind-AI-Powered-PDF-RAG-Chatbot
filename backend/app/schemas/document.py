"""Pydantic schemas for document API."""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict

from app.core.exceptions import DOCUMENT_ERRORS
from app.models import DocumentStatus  # single source of truth


class DocumentBase(BaseModel):
    """Base document schema."""

    original_filename: str


class DocumentResponse(DocumentBase):
    """Document response schema."""

    id: str
    user_id: str
    file_size: int
    page_count: int
    chunk_count: int
    mime_type: str
    status: DocumentStatus
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    created_at: datetime
    processed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_doc(cls, doc) -> "DocumentResponse":
        safe_error = DOCUMENT_ERRORS.get(doc.error_code)
        return cls(
            id=str(doc.id),
            user_id=doc.user_id,
            original_filename=doc.original_filename.replace("\\", "/").rsplit("/", 1)[-1] or "PDF",
            file_size=doc.file_size,
            page_count=doc.page_count,
            chunk_count=doc.chunk_count,
            mime_type=doc.mime_type,
            status=doc.status,
            error_code=doc.error_code if safe_error else None,
            error_message=safe_error[1] if safe_error else "Document processing failed." if doc.error_message else None,
            created_at=doc.created_at,
            processed_at=doc.processed_at,
        )


class DocumentListResponse(BaseModel):
    """Document list response with pagination."""

    documents: List[DocumentResponse]
    total: int
    page: int
    page_size: int


class DocumentBatchItem(BaseModel):
    original_filename: str
    document_id: str | None = None
    status: DocumentStatus | Literal["rejected"]
    success: bool
    error_code: str | None = None
    error_message: str | None = None


class DocumentBatchResponse(BaseModel):
    outcomes: list[DocumentBatchItem]
    succeeded: int
    failed: int


class ReprocessResponse(BaseModel):
    """Document reprocess response."""

    id: str
    status: DocumentStatus
    message: str
