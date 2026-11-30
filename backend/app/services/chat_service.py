"""Chat service for managing chat sessions and messages."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import List, Optional
from uuid import UUID

from beanie import PydanticObjectId
from pymongo import UpdateOne
from pymongo.errors import PyMongoError

from app.config import get_settings
from app.models import ChatSession, Message, MessageRole, SourceCitation, User
from app.schemas.chat import ChatSessionCreate, ChatSessionUpdate
from app.utils.logging import get_logger

logger = get_logger(__name__)


class TurnConflict(ValueError):
    """A request ID already belongs to a different question."""


def _turn_message_id(chat_id: str, request_id: UUID, role: MessageRole) -> PydanticObjectId:
    digest = sha256(f"{chat_id}/{request_id}/{role.value}".encode()).digest()
    return PydanticObjectId(digest[:12])


class ChatService:
    """Service for managing chat sessions and messages."""

    async def create_chat(
        self,
        user: User,
        chat_data: ChatSessionCreate,
    ) -> ChatSession:
        """Create a new chat session."""
        chat = ChatSession(
            user_id=str(user.id),
            title=chat_data.title,
            document_ids=chat_data.document_ids,
            llm_provider=chat_data.llm_provider or get_settings().llm_provider,
            system_prompt=chat_data.system_prompt,
        )
        await chat.insert()
        logger.info("Created chat session %s for user %s", chat.id, user.id)
        return chat

    async def get_user_chats(
        self,
        user: User,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[List[ChatSession], int]:
        """Get paginated list of user's chat sessions."""
        query = ChatSession.find(ChatSession.user_id == str(user.id))
        total = await query.count()
        chats = await query.sort(-ChatSession.updated_at).skip((page - 1) * page_size).limit(page_size).to_list()
        return chats, total

    async def get_chat(self, chat_id: str, user: User) -> Optional[ChatSession]:
        """Get a specific chat session by ID."""
        if not PydanticObjectId.is_valid(chat_id):
            return None
        return await ChatSession.find_one(
            ChatSession.id == PydanticObjectId(chat_id),
            ChatSession.user_id == str(user.id),
        )

    async def update_chat(
        self,
        chat: ChatSession,
        update_data: ChatSessionUpdate,
    ) -> ChatSession:
        """Update a chat session."""
        if update_data.title is not None:
            chat.title = update_data.title
        if update_data.llm_provider is not None:
            chat.llm_provider = update_data.llm_provider
        if update_data.system_prompt is not None:
            chat.system_prompt = update_data.system_prompt

        chat.updated_at = datetime.now(timezone.utc)
        await chat.save()
        return chat

    async def delete_chat(self, chat: ChatSession) -> bool:
        """Delete a chat session and all its messages."""
        # Delete all messages in the chat
        await Message.find(Message.chat_id == str(chat.id)).delete()
        # Delete the chat session
        await chat.delete()
        logger.info("Deleted chat session %s", chat.id)
        return True

    async def find_turn(self, chat: ChatSession, request_id: UUID, question: str) -> Message | None:
        chat_id = str(chat.id)
        previous = await Message.find_one(
            Message.id == _turn_message_id(chat_id, request_id, MessageRole.USER), Message.chat_id == chat_id,
        )
        if previous is None:
            return None
        if previous.content != question:
            raise TurnConflict("This request ID is already in use for another question.")
        return await Message.find_one(
            Message.id == _turn_message_id(chat_id, request_id, MessageRole.ASSISTANT), Message.chat_id == chat_id,
        )

    async def save_turn(
        self,
        chat: ChatSession,
        question: str,
        answer: str,
        sources: list[SourceCitation],
        provider: str,
        request_id: UUID | None = None,
    ) -> Message:
        """Persist the answer and its citations in the same assistant document."""
        now = datetime.now(timezone.utc)
        user_message = Message(
            chat_id=str(chat.id),
            role=MessageRole.USER,
            content=question,
            created_at=now,
        )
        assistant_message = Message(
            chat_id=str(chat.id),
            role=MessageRole.ASSISTANT,
            content=answer,
            sources=sources,
            model_used=provider,
            created_at=now + timedelta(milliseconds=1),
        )
        if request_id is None:
            result = await Message.insert_many([user_message, assistant_message], ordered=True)
            assistant_message.id = result.inserted_ids[1]
        else:
            chat_id = str(chat.id)
            user_message.id = _turn_message_id(chat_id, request_id, MessageRole.USER)
            assistant_message.id = _turn_message_id(chat_id, request_id, MessageRole.ASSISTANT)
            # MongoDB's existing _id index makes an interrupted write safe to retry.
            # Match content on the user row to prevent reusing the ID for another question.
            result = await Message.get_pymongo_collection().bulk_write([
                UpdateOne({"_id": user_message.id, "chat_id": chat_id, "content": question},
                          {"$setOnInsert": user_message.model_dump(by_alias=True, exclude={"id"})}, upsert=True),
                UpdateOne({"_id": assistant_message.id, "chat_id": chat_id},
                          {"$setOnInsert": assistant_message.model_dump(by_alias=True, exclude={"id"})}, upsert=True),
            ], ordered=True)
            if 1 not in result.upserted_ids:
                saved = await self.find_turn(chat, request_id, question)
                if saved is None:
                    raise TurnConflict("The saved turn changed before it could be read.")
                return saved
        try:
            await ChatSession.find_one(ChatSession.id == chat.id, ChatSession.user_id == chat.user_id).update({
                "$inc": {"message_count": 2},
                "$max": {"updated_at": assistant_message.created_at},
            })
        except PyMongoError as exc:
            # The messages are already acknowledged. A summary failure must not invite a duplicate retry.
            logger.warning("Could not update chat summary after saving a turn ({})", type(exc).__name__)
        return assistant_message

    async def get_chat_messages(
        self,
        chat: ChatSession,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[List[Message], int]:
        """Get paginated messages for a chat session."""
        query = Message.find(Message.chat_id == str(chat.id))
        total = await query.count()
        messages = await query.sort(Message.created_at, Message.id).skip((page - 1) * page_size).limit(page_size).to_list()
        return messages, total

    async def get_recent_messages(
        self,
        chat: ChatSession,
        limit: int = 10,
        exclude_request_id: UUID | None = None,
    ) -> List[Message]:
        """Get most recent messages for a chat session."""
        query = Message.find(Message.chat_id == str(chat.id))
        if exclude_request_id is not None:
            query = query.find(Message.id != _turn_message_id(str(chat.id), exclude_request_id, MessageRole.USER))
        messages = await query.sort(-Message.created_at, -Message.id).limit(limit).to_list()
        return list(reversed(messages))

    async def clear_chat_history(self, chat: ChatSession) -> bool:
        """Clear all messages from a chat session."""
        await Message.find(Message.chat_id == str(chat.id)).delete()
        chat.message_count = 0
        chat.updated_at = datetime.now(timezone.utc)
        await chat.save()
        logger.info("Cleared history for chat %s", chat.id)
        return True


chat_service = ChatService()
