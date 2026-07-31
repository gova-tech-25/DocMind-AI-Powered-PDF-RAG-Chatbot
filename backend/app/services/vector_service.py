"""Vector store service for ChromaDB operations."""

from __future__ import annotations

from typing import List, Optional

import chromadb
from langchain_classic.embeddings import HuggingFaceEmbeddings
from langchain_classic.schema import Document
from langchain_classic.vectorstores import Chroma

from app.config import get_settings
from app.database import get_chroma_client, get_user_collection_name
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()


class VectorService:
    """Service for managing user-specific ChromaDB vector stores."""

    def __init__(self):
        self._client: Optional[chromadb.PersistentClient] = None

    @property
    def client(self) -> chromadb.PersistentClient:
        if self._client is None:
            self._client = get_chroma_client()
        return self._client

    def get_collection_name(self, user_id: str) -> str:
        """Get the ChromaDB collection name for a user."""
        return get_user_collection_name(user_id)

    def create_vectorstore(
        self,
        user_id: str,
        chunks: List[Document],
        embeddings: HuggingFaceEmbeddings,
    ) -> Chroma:
        """Create a new vector store for a user with document chunks."""
        collection_name = self.get_collection_name(user_id)
        logger.info(
            "Creating vectorstore for user %s with %d chunks in collection '%s'.",
            user_id,
            len(chunks),
            collection_name,
        )

        vectorstore = Chroma.from_documents(
            documents=chunks,
            embedding=embeddings,
            client=self.client,
            collection_name=collection_name,
        )
        logger.info("Vectorstore created successfully for user %s.", user_id)
        return vectorstore

    def load_vectorstore(
        self,
        user_id: str,
        embeddings: HuggingFaceEmbeddings,
    ) -> Optional[Chroma]:
        """Load an existing vector store for a user."""
        collection_name = self.get_collection_name(user_id)

        try:
            self.client.get_collection(collection_name)
        except ValueError:
            logger.warning("Collection '%s' does not exist for user %s.", collection_name, user_id)
            return None

        logger.info("Loading vectorstore for user %s from collection '%s'.", user_id, collection_name)
        vectorstore = Chroma(
            client=self.client,
            collection_name=collection_name,
            embedding_function=embeddings,
        )
        return vectorstore

    def add_documents(self, vectorstore: Chroma, chunks: List[Document]) -> None:
        """Add new document chunks to an existing vector store."""
        logger.info("Adding %d chunks to vectorstore.", len(chunks))
        vectorstore.add_documents(chunks)
        logger.info("Chunks added successfully.")

    def delete_vectorstore(self, user_id: str) -> None:
        """Delete a user's vector store collection."""
        collection_name = self.get_collection_name(user_id)
        try:
            self.client.delete_collection(collection_name)
            logger.info("Deleted vectorstore for user %s.", user_id)
        except ValueError:
            logger.warning("Vectorstore for user %s not found.", user_id)

    def file_exists(self, vectorstore: Chroma, filename: str) -> bool:
        """Check if a file already exists in the vector store."""
        try:
            results = vectorstore.get(where={"source": filename}, limit=1)
            return len(results.get("ids", [])) > 0
        except Exception:
            return False

    def get_collection_stats(self, user_id: str) -> dict:
        """Get statistics about a user's vector store."""
        collection_name = self.get_collection_name(user_id)
        try:
            collection = self.client.get_collection(collection_name)
            count = collection.count()
            return {"collection_name": collection_name, "document_count": count}
        except ValueError:
            return {"collection_name": collection_name, "document_count": 0, "exists": False}


vector_service = VectorService()