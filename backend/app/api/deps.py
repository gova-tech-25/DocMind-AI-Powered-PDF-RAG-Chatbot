"""API dependencies."""

from __future__ import annotations

from fastapi import Depends, HTTPException, status

from app.core.security import get_current_user
from app.models import ChatSession, DocumentMeta, User


async def get_user_chat_session(
    chat_id: str,
    current_user: User = Depends(get_current_user),
) -> ChatSession:
    """Get chat session owned by current user."""
    from app.services.chat_service import chat_service

    chat = await chat_service.get_chat(chat_id, current_user)
    if chat is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat session not found")

    return chat


async def get_user_document(
    document_id: str,
    current_user: User = Depends(get_current_user),
) -> DocumentMeta:
    """Get document owned by current user."""
    from app.services.document_service import document_service

    doc = await document_service.get_document(document_id, current_user)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")

    return doc
