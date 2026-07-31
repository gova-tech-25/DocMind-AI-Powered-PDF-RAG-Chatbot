"""Chat session API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import get_pagination, get_user_chat_session
from app.core.security import get_current_user
from app.models import User
from app.schemas.chat import (
    ChatSessionCreate,
    ChatSessionListResponse,
    ChatSessionResponse,
    ChatSessionUpdate,
    ChatWithMessagesResponse,
)
from app.services import chat_service

router = APIRouter()


@router.post("/", response_model=ChatSessionResponse, status_code=status.HTTP_201_CREATED)
async def create_chat(
    chat_data: ChatSessionCreate,
    current_user: User = Depends(get_current_user),
) -> ChatSessionResponse:
    """Create a new chat session."""
    chat = await chat_service.create_chat(current_user, chat_data)
    return ChatSessionResponse(
        id=str(chat.id),
        user_id=chat.user_id,
        title=chat.title,
        document_ids=chat.document_ids,
        llm_provider=chat.llm_provider,
        system_prompt=chat.system_prompt,
        message_count=chat.message_count,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
    )


@router.get("/", response_model=ChatSessionListResponse)
async def list_chats(
    current_user: User = Depends(get_current_user),
    pagination: tuple[int, int] = Depends(get_pagination),
) -> ChatSessionListResponse:
    """List all chat sessions for the current user."""
    skip, page_size = pagination
    page = (skip // page_size) + 1

    chats, total = await chat_service.get_user_chats(current_user, page, page_size)

    return ChatSessionListResponse(
        sessions=[
            ChatSessionResponse(
                id=str(chat.id),
                user_id=chat.user_id,
                title=chat.title,
                document_ids=chat.document_ids,
                llm_provider=chat.llm_provider,
                system_prompt=chat.system_prompt,
                message_count=chat.message_count,
                created_at=chat.created_at,
                updated_at=chat.updated_at,
            )
            for chat in chats
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{chat_id}", response_model=ChatSessionResponse)
async def get_chat(
    chat: ChatSession = Depends(get_user_chat_session),
) -> ChatSessionResponse:
    """Get a specific chat session."""
    return ChatSessionResponse(
        id=str(chat.id),
        user_id=chat.user_id,
        title=chat.title,
        document_ids=chat.document_ids,
        llm_provider=chat.llm_provider,
        system_prompt=chat.system_prompt,
        message_count=chat.message_count,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
    )


@router.get("/{chat_id}/messages", response_model=ChatWithMessagesResponse)
async def get_chat_with_messages(
    chat: ChatSession = Depends(get_user_chat_session),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
) -> ChatWithMessagesResponse:
    """Get chat session with messages."""
    from app.models import Message
    from app.schemas.chat import MessageResponse, SourceCitationResponse

    messages, total = await chat_service.get_chat_messages(chat, page, page_size)

    return ChatWithMessagesResponse(
        id=str(chat.id),
        user_id=chat.user_id,
        title=chat.title,
        document_ids=chat.document_ids,
        llm_provider=chat.llm_provider,
        system_prompt=chat.system_prompt,
        message_count=chat.message_count,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        messages=[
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
        ],
    )


@router.patch("/{chat_id}", response_model=ChatSessionResponse)
async def update_chat(
    update_data: ChatSessionUpdate,
    chat: ChatSession = Depends(get_user_chat_session),
) -> ChatSessionResponse:
    """Update a chat session."""
    updated_chat = await chat_service.update_chat(chat, update_data)
    return ChatSessionResponse(
        id=str(updated_chat.id),
        user_id=updated_chat.user_id,
        title=updated_chat.title,
        document_ids=updated_chat.document_ids,
        llm_provider=updated_chat.llm_provider,
        system_prompt=updated_chat.system_prompt,
        message_count=updated_chat.message_count,
        created_at=updated_chat.created_at,
        updated_at=updated_chat.updated_at,
    )


@router.delete("/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat(
    chat: ChatSession = Depends(get_user_chat_session),
) -> None:
    """Delete a chat session."""
    await chat_service.delete_chat(chat)


@router.post("/{chat_id}/clear", status_code=status.HTTP_204_NO_CONTENT)
async def clear_chat_history(
    chat: ChatSession = Depends(get_user_chat_session),
) -> None:
    """Clear all messages from a chat session."""
    await chat_service.clear_chat_history(chat)