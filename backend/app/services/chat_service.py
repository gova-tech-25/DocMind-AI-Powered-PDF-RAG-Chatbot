"""Chat service for managing chat sessions and messages."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional

from app.models import ChatSession, Message, MessageRole, SourceCitation, User
from app.schemas.chat import ChatSessionCreate, ChatSessionUpdate
from app.services.rag_service import get_memory
from app.utils.logging import get_logger

logger = get_logger(__name__)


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
            llm_provider=chat_data.llm_provider or user.default_llm_provider,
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
        chat = await ChatSession.get(chat_id)
        if chat and chat.user_id == str(user.id):
            return chat
        return None

    async def get_chat_with_messages(
        self,
        chat_id: str,
        user: User,
        page: int = 1,
        page_size: int = 50,
    ) -> Optional[ChatSession]:
        """Get chat session with its messages."""
        chat = await self.get_chat(chat_id, user)
        if not chat:
            return None
        return chat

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

    async def add_message(
        self,
        chat: ChatSession,
        role: MessageRole,
        content: str,
        sources: List[SourceCitation] = None,
        tokens_used: Optional[int] = None,
        model_used: Optional[str] = None,
    ) -> Message:
        """Add a message to a chat session."""
        message = Message(
            chat_id=str(chat.id),
            role=role,
            content=content,
            sources=sources or [],
            tokens_used=tokens_used,
            model_used=model_used,
        )
        await message.insert()

        # Update chat session
        chat.message_count += 1
        chat.updated_at = datetime.now(timezone.utc)
        await chat.save()

        return message

    async def get_chat_messages(
        self,
        chat: ChatSession,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[List[Message], int]:
        """Get paginated messages for a chat session."""
        query = Message.find(Message.chat_id == str(chat.id))
        total = await query.count()
        messages = await query.sort(Message.created_at).skip((page - 1) * page_size).limit(page_size).to_list()
        return messages, total

    async def get_recent_messages(
        self,
        chat: ChatSession,
        limit: int = 10,
    ) -> List[Message]:
        """Get most recent messages for a chat session."""
        messages = await Message.find(Message.chat_id == str(chat.id)).sort(-Message.created_at).limit(limit).to_list()
        return list(reversed(messages))

    def create_memory_from_messages(self, messages: List[Message]) -> "ConversationBufferMemory":
        """Create a LangChain memory from message history."""
        from langchain_classic.memory import ConversationBufferMemory

        memory = ConversationBufferMemory(
            return_messages=True,
            memory_key="chat_history",
            output_key="answer",
        )

        for msg in messages:
            if msg.role == MessageRole.USER:
                memory.chat_memory.add_user_message(msg.content)
            elif msg.role == MessageRole.ASSISTANT:
                memory.chat_memory.add_ai_message(msg.content)

        return memory

    async def clear_chat_history(self, chat: ChatSession) -> bool:
        """Clear all messages from a chat session."""
        await Message.find(Message.chat_id == str(chat.id)).delete()
        chat.message_count = 0
        chat.updated_at = datetime.now(timezone.utc)
        await chat.save()
        logger.info("Cleared history for chat %s", chat.id)
        return True


chat_service = ChatService()