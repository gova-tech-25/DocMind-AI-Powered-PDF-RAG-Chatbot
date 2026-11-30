"""Pydantic schemas package."""

from __future__ import annotations

from app.schemas.auth import (
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    Token,
    UserCreate,
    UserResponse,
)
from app.schemas.chat import (
    ChatSessionBase,
    ChatSessionCreate,
    ChatSessionListResponse,
    ChatSessionResponse,
    ChatSessionUpdate,
    ChatWithMessagesResponse,
    MessageResponse,
    SourceCitationResponse,
)
from app.schemas.document import (
    DocumentBatchItem,
    DocumentBatchResponse,
    DocumentListResponse,
    DocumentResponse,
    DocumentStatus,
    ReprocessResponse,
)
from app.schemas.health import HealthResponse, ReadinessResponse
from app.schemas.query import QueryRequest, QueryResponse, StreamEvent

__all__ = [
    # Auth
    "UserCreate",
    "UserResponse",
    "Token",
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
    "MessageResponse",
    "SourceCitationResponse",
    # Document
    "DocumentResponse",
    "DocumentBatchItem",
    "DocumentBatchResponse",
    "DocumentListResponse",
    "DocumentStatus",
    "ReprocessResponse",
    # Query
    "QueryRequest",
    "QueryResponse",
    "StreamEvent",
    # Health
    "HealthResponse",
    "ReadinessResponse",
]
