"""MongoDB document models using Beanie ODM."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import List, Optional

from beanie import Document, Indexed
from pydantic import EmailStr, Field
from pymongo import IndexModel, ASCENDING, DESCENDING


class DocumentStatus(str, Enum):
    """Document processing status."""

    UPLOADING = "uploading"
    PROCESSING = "processing"
    READY = "ready"
    ERROR = "error"


class MessageRole(str, Enum):
    """Chat message role."""

    USER = "user"
    ASSISTANT = "assistant"


class SourceCitation(Document):
    """Source citation for RAG responses."""

    file: str
    page: int
    chunk_id: Optional[str] = None
    score: Optional[float] = None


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
    created_at: datetime = Field(default_factory=datetime.utcnow)
    processed_at: Optional[datetime] = None

    class Settings:
        name = "documents"
        indexes = [
            IndexModel([("user_id", ASCENDING), ("created_at", DESCENDING)]),
            IndexModel([("status", ASCENDING)]),
        ]