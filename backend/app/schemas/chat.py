"""Pydantic schemas for chat API."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models import SourceCitation

if TYPE_CHECKING:
    from app.models import ChatSession, Message


class SourceCitationResponse(SourceCitation):
    """Source citation response schema."""

    pass


class MessageBase(BaseModel):
    """Base message schema."""

    role: str
    content: str


class MessageResponse(MessageBase):
    """Message response schema."""

    id: str
    chat_id: str
    sources: List[SourceCitationResponse] = []
    tokens_used: Optional[int] = None
    model_used: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_doc(cls, msg: "Message") -> "MessageResponse":
        return cls(
            id=str(msg.id),
            chat_id=str(msg.chat_id),
            role=msg.role.value if hasattr(msg.role, "value") else msg.role,
            content=msg.content,
            sources=[SourceCitationResponse.model_validate(s) for s in msg.sources],
            tokens_used=msg.tokens_used,
            model_used=msg.model_used,
            created_at=msg.created_at,
        )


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

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_doc(cls, chat: "ChatSession") -> "ChatSessionResponse":
        return cls(
            id=str(chat.id),
            user_id=chat.user_id,
            title=chat.title,
            llm_provider=chat.llm_provider,
            system_prompt=chat.system_prompt,
            document_ids=chat.document_ids,
            message_count=chat.message_count,
            created_at=chat.created_at,
            updated_at=chat.updated_at,
        )


class ChatSessionListResponse(BaseModel):
    """Chat session list response with pagination."""

    sessions: List[ChatSessionResponse]
    total: int
    page: int
    page_size: int


class ChatWithMessagesResponse(ChatSessionResponse):
    """Chat session with messages."""

    messages: List[MessageResponse] = []
