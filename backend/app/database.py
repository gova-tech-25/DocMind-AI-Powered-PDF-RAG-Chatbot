"""Database initialization for MongoDB and ChromaDB."""

from __future__ import annotations

import chromadb
from beanie import init_beanie
from pymongo import AsyncMongoClient
from pymongo.write_concern import WriteConcern

from app.config import get_settings
from app.models import User, ChatSession, Message, DocumentMeta
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()

_mongo_client: AsyncMongoClient | None = None
_chroma_client: chromadb.PersistentClient | None = None


async def init_mongodb() -> AsyncMongoClient:
    """Initialize MongoDB connection and Beanie ODM."""
    global _mongo_client

    if _mongo_client is not None:
        return _mongo_client

    client = AsyncMongoClient(_settings.mongodb_uri, serverSelectionTimeoutMS=5000)
    try:
        db = client[_settings.mongodb_db]
        await init_beanie(
            database=db,
            document_models=[User, ChatSession, Message, DocumentMeta],
        )
        await db["refresh_sessions"].create_index("expires_at", expireAfterSeconds=0)
        for name in ("websocket_tickets", "websocket_ticket_limits"):
            await db[name].create_index("expires_at", expireAfterSeconds=0)
    except Exception:
        await client.close()
        raise
    _mongo_client = client

    logger.info("MongoDB initialized with Beanie ODM")
    return _mongo_client


async def close_mongodb() -> None:
    """Close MongoDB connection."""
    global _mongo_client

    if _mongo_client is not None:
        await _mongo_client.close()
        _mongo_client = None
        logger.info("MongoDB connection closed")


def get_mongo_client() -> AsyncMongoClient:
    """Get MongoDB client instance."""
    if _mongo_client is None:
        raise RuntimeError("MongoDB not initialized. Call init_mongodb() first.")
    return _mongo_client


def get_refresh_sessions():
    """Return the session collection with durable acknowledgement for rotations."""
    return get_mongo_client()[_settings.mongodb_db].get_collection(
        "refresh_sessions", write_concern=WriteConcern(w="majority", j=True)
    )


def get_websocket_tickets():
    return get_mongo_client()[_settings.mongodb_db].get_collection(
        "websocket_tickets", write_concern=WriteConcern(w="majority", j=True)
    )


def get_websocket_ticket_limits():
    return get_mongo_client()[_settings.mongodb_db].get_collection(
        "websocket_ticket_limits", write_concern=WriteConcern(w="majority", j=True)
    )


def get_chroma_client() -> chromadb.PersistentClient:
    """Get or create ChromaDB persistent client."""
    global _chroma_client

    if _chroma_client is not None:
        return _chroma_client

    import os
    os.makedirs(_settings.chroma_persist_dir, exist_ok=True)

    logger.info("Initializing ChromaDB at {}", _settings.chroma_persist_dir)
    _chroma_client = chromadb.PersistentClient(path=_settings.chroma_persist_dir)

    return _chroma_client


def get_user_collection_name(user_id: str) -> str:
    """Get ChromaDB collection name for a specific user."""
    return f"{_settings.chroma_collection_prefix}{user_id}_pdf_chatbot"


async def init_database() -> None:
    """Initialize all database connections."""
    await init_mongodb()
    get_chroma_client()
    logger.info("All databases initialized")


async def close_database() -> None:
    """Close all database connections."""
    await close_mongodb()
    global _chroma_client
    _chroma_client = None
    logger.info("All databases closed")
