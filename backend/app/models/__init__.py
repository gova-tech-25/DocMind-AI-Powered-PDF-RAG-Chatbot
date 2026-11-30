"""MongoDB document models using Beanie ODM."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import Enum
from typing import List, Optional

from beanie import Document, Indexed
from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationError, field_validator
from pymongo import IndexModel, ASCENDING, DESCENDING


class DocumentStatus(str, Enum):
    """Document processing status."""

    UPLOADING = "uploading"
    PROCESSING = "processing"
    READY = "ready"
    ERROR = "error"
    DELETING = "deleting"


class MessageRole(str, Enum):
    """Chat message role."""

    USER = "user"
    ASSISTANT = "assistant"


class SourceCitation(BaseModel):
    """A citation embedded in its message."""

    model_config = ConfigDict(from_attributes=True)

    file: str
    page: int = Field(ge=1)
    chunk_id: Optional[str] = None
    score: Optional[float] = Field(default=None, allow_inf_nan=False, description="Raw Chroma distance for new citations. Lower is closer.")
    excerpt: Optional[str] = None
    source_id: Optional[str] = None
    document_id: Optional[str] = None
    rank: Optional[int] = Field(default=None, ge=1)

    @field_validator("file")
    @classmethod
    def filename_only(cls, value: str) -> str:
        name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if not name or name in {".", ".."}:
            raise ValueError("A PDF filename is required")
        return name


class User(Document):
    """User account model."""

    email: Indexed(EmailStr, unique=True)
    hashed_password: str
    full_name: Optional[str] = None
    is_active: bool = True
    is_superuser: bool = False
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    last_login: Optional[datetime] = None

    # User preferences
    default_llm_provider: str = "gemini"
    retrieval_k: int = 4

    class Settings:
        name = "users"
        indexes = [
            IndexModel([("email", ASCENDING)], unique=True),
            IndexModel([("created_at", DESCENDING)]),
        ]


class ChatSession(Document):
    """Chat session model."""

    user_id: Indexed(str)
    title: str
    document_ids: List[str] = Field(default_factory=list)
    llm_provider: str = "gemini"
    system_prompt: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    message_count: int = 0

    class Settings:
        name = "chat_sessions"
        indexes = [
            IndexModel([("user_id", ASCENDING), ("created_at", DESCENDING)]),
            IndexModel([("updated_at", DESCENDING)]),
        ]


class Message(Document):
    """Chat message model."""

    chat_id: Indexed(str)
    role: MessageRole
    content: str
    sources: List[SourceCitation] = Field(default_factory=list)
    tokens_used: Optional[int] = None
    model_used: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)

    @field_validator("sources", mode="before")
    @classmethod
    def read_embedded_citations(cls, value):
        """Accept older embedded shapes without rewriting stored messages."""
        if isinstance(value, Mapping):
            value = [value]
        if not isinstance(value, (list, tuple)):
            return []

        parsed = []
        for item in value:
            if isinstance(item, Mapping):
                item = dict(item)
                if "file" not in item:
                    item["file"] = (
                        item.get("original_filename") or item.get("original_source")
                        or item.get("filename") or item.get("source")
                    )
            try:
                parsed.append(SourceCitation.model_validate(item))
            except ValidationError:
                continue
        return parsed

    class Settings:
        name = "messages"
        indexes = [
            IndexModel([("chat_id", ASCENDING), ("created_at", ASCENDING)]),
        ]


class DocumentMeta(Document):
    """Document metadata model."""

    user_id: Indexed(str)
    filename: str
    original_filename: str
    file_size: int
    page_count: int
    chunk_count: int
    mime_type: str = "application/pdf"
    storage_path: str
    vectorstore_collection: str
    status: DocumentStatus = DocumentStatus.UPLOADING
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    processed_at: Optional[datetime] = None

    class Settings:
        name = "documents"
        indexes = [
            IndexModel([("user_id", ASCENDING), ("created_at", DESCENDING)]),
            IndexModel([("status", ASCENDING)]),
        ]
