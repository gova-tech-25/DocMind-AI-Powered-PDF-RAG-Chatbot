"""Pydantic schemas package."""

from __future__ import annotations

from app.schemas.auth import (
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    Token,
    TokenPayload,
    UserBase,
    UserCreate,
    UserResponse,
    UserUpdate,
)
from app.schemas.chat import (
    ChatSessionBase,
    ChatSessionCreate,
    ChatSessionListResponse,
    ChatSessionResponse,
    ChatSessionUpdate,
    ChatWithMessagesResponse,
    MessageBase,
    MessageCreate,
    MessageResponse,
    SourceCitationBase,
    SourceCitationResponse,
)
from app.schemas.document import (
    DocumentBase,
    DocumentCreate,
    DocumentListResponse,
    DocumentResponse,
    DocumentStatus,
    DocumentUpdate,
    DocumentUploadResponse,
    ReprocessResponse,
)
from app.schemas.health import HealthResponse, ReadinessResponse
from app.schemas.query import QueryRequest, QueryResponse, StreamEvent

__all__ = [
    # Auth
    "UserBase",
    "UserCreate",
    "UserUpdate",
    "UserResponse",
    "Token",
    "TokenPayload",
    "LoginRequest",
    "RefreshRequest",
    "MessageResponse",
    # Chat
    "ChatSessionBase",
    "ChatSessionCreate",
    "ChatSessionUpdate",
    "ChatSessionResponse",
    "ChatSessionListResponse",
    "ChatWithMessagesResponse",
    "MessageBase",
    "MessageCreate",
    "MessageResponse",
    "SourceCitationBase",
    "SourceCitationResponse",
    # Document
    "DocumentBase",
    "DocumentCreate",
    "DocumentUpdate",
    "DocumentResponse",
    "DocumentListResponse",
    "DocumentStatus",
    "DocumentUploadResponse",
    "ReprocessResponse",
    # Query
    "QueryRequest",
    "QueryResponse",
    "StreamEvent",
    # Health
    "HealthResponse",
    "ReadinessResponse",
]