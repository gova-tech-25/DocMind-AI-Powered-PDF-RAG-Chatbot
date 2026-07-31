"""Pydantic schemas for chat API."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


class SourceCitationBase(BaseModel):
    """Source citation schema."""

    file: str
    page: int
    chunk_id: Optional[str] = None
    score: Optional[float] = None


class SourceCitationResponse(SourceCitationBase):
    """Source citation response schema."""

    pass


class MessageBase(BaseModel):
    """Base message schema."""

    role: str
    content: str


class MessageCreate(MessageBase):
    """Message creation schema."""

    pass


class MessageResponse(MessageBase):
    """Message response schema."""

    id: str
    chat_id: str
    sources: List[SourceCitationResponse] = []
    tokens_used: Optional[int] = None
    model_used: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class ChatSessionBase(BaseModel):
    """Base chat session schema."""

    title: str = Field(..., min_length=1, max_length=200)
    llm_provider: Optional[str] = None
    system_prompt: Optional[str] = None


class ChatSessionCreate(ChatSessionBase):
    """Chat session creation schema."""

    document_ids: List[str] = []


class ChatSessionUpdate(BaseModel):
    """Chat session update schema."""

    title: Optional[str] = Field(None, min_length=1, max_length=200)
    llm_provider: Optional[str] = None
    system_prompt: Optional[str] = None


class ChatSessionResponse(ChatSessionBase):
    """Chat session response schema."""

    id: str
    user_id: str
    document_ids: List[str]
    message_count: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class ChatSessionListResponse(BaseModel):
    """Chat session list response with pagination."""

    sessions: List[ChatSessionResponse]
    total: int
    page: int
    page_size: int


class ChatWithMessagesResponse(ChatSessionResponse):
    """Chat session with messages."""

    messages: List[MessageResponse] = []