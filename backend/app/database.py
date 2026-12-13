"""Lifecycle and collection names for the shared embedded Chroma store."""

from __future__ import annotations

import chromadb
from app.config import get_settings
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()

_chroma_client: chromadb.PersistentClient | None = None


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
    """Initialize embedded Chroma."""
    get_chroma_client()


async def close_database() -> None:
    """Release this lifespan's reference to the embedded Chroma client."""
    global _chroma_client
    _chroma_client = None
