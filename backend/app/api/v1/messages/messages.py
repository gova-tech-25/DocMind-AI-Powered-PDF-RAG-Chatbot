"""Messages API endpoints."""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import get_pagination, get_user_chat_session
from app.core.security import get_current_user
from app.models import ChatSession, Message, User
from app.schemas.chat import MessageResponse, SourceCitationResponse
from app.services import chat_service

router = APIRouter()


@router.get("/", response_model=List[MessageResponse])
async def list_messages(
    chat: ChatSession = Depends(get_user_chat_session),
    pagination: tuple[int, int] = Depends(get_pagination),
    role: Optional[str] = Query(None, description="Filter by message role (user/assistant)"),
) -> List[MessageResponse]:
    """List all messages in a chat session."""
    skip, page_size = pagination
    page = (skip // page_size) + 1

    messages, _ = await chat_service.get_chat_messages(chat, page, page_size)

    # Filter by role if specified
    if role:
        messages = [msg for msg in messages if msg.role.value == role]

    return [
        MessageResponse(
            id=str(msg.id),
            chat_id=str(msg.chat_id),
            role=msg.role.value,
            content=msg.content,
            sources=[
                SourceCitationResponse(
                    file=s.file,
                    page=s.page,
                    chunk_id=s.chunk_id,
                    score=s.score,
                )
                for s in msg.sources
            ],
            tokens_used=msg.tokens_used,
            model_used=msg.model_used,
            created_at=msg.created_at,
        )
        for msg in messages
    ]


@router.get("/{message_id}", response_model=MessageResponse)
async def get_message(
    message_id: str,
    chat: ChatSession = Depends(get_user_chat_session),
) -> MessageResponse:
    """Get a specific message."""
    # Get message from chat service
    messages, _ = await chat_service.get_chat_messages(chat, page=1, page_size=100)
    message = next((msg for msg in messages if str(msg.id) == message_id), None)

    if not message:
        from app.core.exceptions import NotFoundException
        raise NotFoundException("Message", message_id)

    return MessageResponse(
        id=str(message.id),
        chat_id=str(message.chat_id),
        role=message.role.value,
        content=message.content,
        sources=[
            SourceCitationResponse(
                file=s.file,
                page=s.page,
                chunk_id=s.chunk_id,
                score=s.score,
            )
            for s in message.sources
        ],
        tokens_used=message.tokens_used,
        model_used=message.model_used,
        created_at=message.created_at,
    )


@router.delete("/{message_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_message(
    message_id: str,
    chat: ChatSession = Depends(get_user_chat_session),
) -> None:
    """Delete a specific message."""
    # Get the message
    message = await Message.find_one(Message.id == message_id, Message.chat_id == str(chat.id))
    if not message:
        from app.core.exceptions import NotFoundException
        raise NotFoundException("Message", message_id)

    # Delete the message
    await message.delete()

    # Update chat session message count
    chat.message_count = max(0, chat.message_count - 1)
    chat.updated_at = chat.created_at.__class__.utcnow()
    await chat.save()