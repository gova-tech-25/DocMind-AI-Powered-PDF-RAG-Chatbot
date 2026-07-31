"""Services package."""

from __future__ import annotations

from app.services.auth_service import (
    authenticate_user,
    create_access_token,
    create_refresh_token,
    create_user,
    decode_token,
    get_user_by_email,
    get_user_by_id,
    hash_password,
    verify_password,
)
from app.services.chat_service import chat_service
from app.services.document_service import document_service
from app.services.llm_service import build_chain, get_llm, query_chain, stream_response
from app.services.rag_service import (
    add_documents_to_vectorstore,
    create_user_vectorstore,
    file_exists_in_vectorstore,
    get_embeddings,
    get_memory,
    get_retriever,
    get_splitter,
    load_pdf,
    load_pdfs,
    load_user_vectorstore,
    retrieve_documents,
    split_documents,
)
from app.services.vector_service import vector_service

__all__ = [
    # Auth
    "authenticate_user",
    "create_access_token",
    "create_refresh_token",
    "create_user",
    "decode_token",
    "get_user_by_email",
    "get_user_by_id",
    "hash_password",
    "verify_password",
    # Chat
    "chat_service",
    # Document
    "document_service",
    # LLM
    "build_chain",
    "get_llm",
    "query_chain",
    "stream_response",
    # RAG
    "add_documents_to_vectorstore",
    "create_user_vectorstore",
    "file_exists_in_vectorstore",
    "get_embeddings",
    "get_memory",
    "get_retriever",
    "get_splitter",
    "load_pdf",
    "load_pdfs",
    "load_user_vectorstore",
    "retrieve_documents",
    "split_documents",
    # Vector
    "vector_service",
]