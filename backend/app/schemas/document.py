"""Pydantic schemas for document API."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field


class DocumentStatus(str, Enum):
    """Document processing status."""

    UPLOADING = "uploading"
    PROCESSING = "processing"
    READY = "ready"
    ERROR = "error"


class DocumentBase(BaseModel):
    """Base document schema."""

    filename: str
    original_filename: str


class DocumentCreate(DocumentBase):
    """Document creation schema."""

    file_size: int
    page_count: int
    mime_type: str = "application/pdf"
    storage_path: str


class DocumentUpdate(BaseModel):
    """Document update schema."""

    status: Optional[DocumentStatus] = None
    error_message: Optional[str] = None
    chunk_count: Optional[int] = None
    processed_at: Optional[datetime] = None


class DocumentResponse(DocumentBase):
    """Document response schema."""

    id: str
    user_id: str
    file_size: int
    page_count: int
    chunk_count: int
    mime_type: str
    storage_path: str
    vectorstore_collection: str
    status: DocumentStatus
    error_message: Optional[str] = None
    created_at: datetime
    processed_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class DocumentListResponse(BaseModel):
    """Document list response with pagination."""

    documents: List[DocumentResponse]
    total: int
    page: int
    page_size: int


class DocumentUploadResponse(BaseModel):
    """Document upload response."""

    id: str
    filename: str
    status: DocumentStatus
    message: str


class ReprocessResponse(BaseModel):
    """Document reprocess response."""

    id: str
    status: DocumentStatus
    message: str