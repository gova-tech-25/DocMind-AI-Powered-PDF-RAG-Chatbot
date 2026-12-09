"""Pydantic schemas for query API."""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.chat import SourceCitationResponse


class QueryRequest(BaseModel):
    """Query request schema."""

    question: str = Field(..., min_length=1, max_length=4000)
    chat_id: Optional[str] = None
    llm_provider: Optional[str] = None
    retrieval_k: Optional[int] = Field(None, ge=1, le=20)
    stream: bool = False
    request_id: UUID | None = None


class WebSocketTicketRequest(BaseModel):
    chat_id: str


class WebSocketTicketResponse(BaseModel):
    ticket: str
    expires_at: datetime


class QueryResponse(BaseModel):
    """Query response schema."""

    answer: str
    sources: List[SourceCitationResponse] = []
    chat_id: Optional[str] = None
    tokens_used: Optional[int] = None
    model_used: Optional[str] = None
    message_id: str | None = None


class StreamEvent(BaseModel):
    """Server-sent event for streaming."""

    type: Literal["start", "delta", "complete", "cancelled", "error"]
    request_id: UUID | None = None
    mode: Literal["native", "buffered", "no_evidence", "replay"] | None = None
    content: Optional[str] = None
    result: QueryResponse | None = None
