"""Chat session API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import get_user_chat_session
from app.core.security import get_current_user
from app.models import ChatSession, User
from app.schemas.chat import (
    ChatSessionCreate,
    ChatSessionListResponse,
    ChatSessionResponse,
    ChatSessionUpdate,
    ChatWithMessagesResponse,
    MessageResponse,
)
from app.services.chat_service import chat_service

router = APIRouter()


@router.post("/", response_model=ChatSessionResponse, status_code=status.HTTP_201_CREATED)
async def create_chat(
    chat_data: ChatSessionCreate,
    current_user: User = Depends(get_current_user),
) -> ChatSessionResponse:
    """Create a new chat session."""
    chat = await chat_service.create_chat(current_user, chat_data)
    return ChatSessionResponse.from_doc(chat)


@router.get("/", response_model=ChatSessionListResponse)
async def list_chats(
    current_user: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
) -> ChatSessionListResponse:
    """List all chat sessions for the current user."""
    chats, total = await chat_service.get_user_chats(current_user, page, page_size)

    return ChatSessionListResponse(
        sessions=[ChatSessionResponse.from_doc(chat) for chat in chats],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{chat_id}", response_model=ChatSessionResponse)
async def get_chat(
    chat: ChatSession = Depends(get_user_chat_session),
) -> ChatSessionResponse:
    """Get a specific chat session."""
    return ChatSessionResponse.from_doc(chat)


@router.get("/{chat_id}/messages", response_model=ChatWithMessagesResponse)
async def get_chat_with_messages(
    chat: ChatSession = Depends(get_user_chat_session),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
) -> ChatWithMessagesResponse:
    """Get chat session with messages."""
    messages, _ = await chat_service.get_chat_messages(chat, page, page_size)

    response = ChatWithMessagesResponse.from_doc(chat)
    response.messages = [MessageResponse.from_doc(msg) for msg in messages]
    return response


@router.patch("/{chat_id}", response_model=ChatSessionResponse)
async def update_chat(
    update_data: ChatSessionUpdate,
    chat: ChatSession = Depends(get_user_chat_session),
) -> ChatSessionResponse:
    """Update a chat session."""
    updated_chat = await chat_service.update_chat(chat, update_data)
    return ChatSessionResponse.from_doc(updated_chat)


@router.delete("/{chat_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_chat(
    chat: ChatSession = Depends(get_user_chat_session),
) -> None:
    """Delete a chat session."""
    await chat_service.delete_chat(chat)


@router.post("/{chat_id}/clear", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def clear_chat_history(
    chat: ChatSession = Depends(get_user_chat_session),
) -> None:
    """Clear all messages from a chat session."""
    await chat_service.clear_chat_history(chat)
