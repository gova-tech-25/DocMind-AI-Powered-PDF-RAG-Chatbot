"""API dependencies."""

from __future__ import annotations

from typing import AsyncGenerator, Optional

from fastapi import Depends, Query
from pymongo import ASCENDING, DESCENDING

from app.core.security import get_current_user
from app.models import ChatSession, DocumentMeta, Message, User
from app.schemas.chat import MessageRole
from app.schemas.document import DocumentStatus


async def get_pagination(
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
) -> tuple[int, int]:
    """Get pagination parameters."""
    skip = (page - 1) * page_size
    return skip, page_size


async def get_user_chat_session(
    chat_id: str,
    current_user: User = Depends(get_current_user),
) -> ChatSession:
    """Get chat session owned by current user."""
    chat = await ChatSession.get(chat_id)
    if not chat:
        from app.core.exceptions import NotFoundException
        raise NotFoundException("Chat session", chat_id)

    if chat.user_id != str(current_user.id):
        from app.core.exceptions import ForbiddenException
        raise ForbiddenException("Not authorized to access this chat session")

    return chat


async def get_user_document(
    document_id: str,
    current_user: User = Depends(get_current_user),
) -> DocumentMeta:
    """Get document owned by current user."""
    doc = await DocumentMeta.get(document_id)
    if not doc:
        from app.core.exceptions import NotFoundException
        raise NotFoundException("Document", document_id)

    if doc.user_id != str(current_user.id):
        from app.core.exceptions import ForbiddenException
        raise ForbiddenException("Not authorized to access this document")

    return doc


def get_sort_params(
    sort_by: str = "created_at",
    sort_order: str = "desc",
) -> list[tuple[str, int]]:
    """Get sort parameters for queries."""
    order = DESCENDING if sort_order.lower() == "desc" else ASCENDING
    return [(sort_by, order)]