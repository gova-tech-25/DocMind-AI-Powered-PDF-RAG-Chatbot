"""Messages API endpoints."""

from __future__ import annotations

from typing import List, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_user_chat_session
from app.models import ChatSession, Message
from app.schemas.chat import MessageResponse

router = APIRouter()


@router.get("/", response_model=List[MessageResponse])
async def list_messages(
    chat: ChatSession = Depends(get_user_chat_session),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    role: Optional[str] = Query(None, description="Filter by message role (user/assistant)"),
) -> List[MessageResponse]:
    """List all messages in a chat session."""
    query = Message.find(Message.chat_id == str(chat.id))
    if role:
        query = query.find(Message.role == role)

    messages = (
        await query.sort(Message.created_at)
        .skip((page - 1) * page_size)
        .limit(page_size)
        .to_list()
    )
    return [MessageResponse.from_doc(msg) for msg in messages]


async def get_owned_message(
    message_id: str,
    chat: ChatSession = Depends(get_user_chat_session),
) -> Message:
    if not PydanticObjectId.is_valid(message_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found")
    message = await Message.find_one(
        Message.id == PydanticObjectId(message_id),
        Message.chat_id == str(chat.id),
    )
    if message is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found")
    return message


@router.get("/{message_id}", response_model=MessageResponse)
async def get_message(
    message: Message = Depends(get_owned_message),
) -> MessageResponse:
    """Get a specific message."""
    return MessageResponse.from_doc(message)


@router.delete("/{message_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_message(
    message: Message = Depends(get_owned_message),
    chat: ChatSession = Depends(get_user_chat_session),
) -> None:
    """Delete a specific message."""
    await message.delete()

    chat.message_count = max(0, chat.message_count - 1)
    chat.updated_at = chat.created_at.__class__.utcnow()
    await chat.save()
