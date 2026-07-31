"""Pydantic schemas for query API."""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

from app.schemas.chat import SourceCitationResponse


class QueryRequest(BaseModel):
    """Query request schema."""

    question: str = Field(..., min_length=1, max_length=4000)
    chat_id: Optional[str] = None
    llm_provider: Optional[str] = None
    retrieval_k: Optional[int] = Field(None, ge=1, le=20)
    stream: bool = False


class QueryResponse(BaseModel):
    """Query response schema."""

    answer: str
    sources: List[SourceCitationResponse] = []
    chat_id: Optional[str] = None
    tokens_used: Optional[int] = None
    model_used: Optional[str] = None


class StreamEvent(BaseModel):
    """Server-sent event for streaming."""

    type: str
    content: Optional[str] = None
    sources: Optional[List[SourceCitationResponse]] = None
    chat_id: Optional[str] = None
    done: bool = False
    error: Optional[str] = None