"""Lazy service exports that keep auth imports independent of the model stack."""

from __future__ import annotations

from importlib import import_module

_EXPORTS = {
    "auth_service": ("auth_service", None),
    "chat_service": ("chat_service", None),
    "document_service": ("document_service", None),
    "llm_service": ("llm_service", None),
    "provider_config": ("provider_config", None),
    "rag_service": ("rag_service", None),
    "authenticate_user": ("auth_service", "authenticate_user"),
    "create_access_token": ("auth_service", "create_access_token"),
    "create_refresh_token": ("auth_service", "create_refresh_token"),
    "create_user": ("auth_service", "create_user"),
    "decode_token": ("auth_service", "decode_token"),
    "get_user_by_email": ("auth_service", "get_user_by_email"),
    "get_user_by_id": ("auth_service", "get_user_by_id"),
    "hash_password": ("auth_service", "hash_password"),
    "verify_password": ("auth_service", "verify_password"),
    "get_llm": ("llm_service", "get_llm"),
    "answer_question": ("llm_service", "answer_question"),
    "add_documents_to_vectorstore": ("rag_service", "add_documents_to_vectorstore"),
    "create_user_vectorstore": ("rag_service", "create_user_vectorstore"),
    "file_exists_in_vectorstore": ("rag_service", "file_exists_in_vectorstore"),
    "get_embeddings": ("rag_service", "get_embeddings"),
    "get_splitter": ("rag_service", "get_splitter"),
    "load_pdf": ("rag_service", "load_pdf"),
    "load_pdfs": ("rag_service", "load_pdfs"),
    "load_user_vectorstore": ("rag_service", "load_user_vectorstore"),
    "retrieve_evidence": ("rag_service", "retrieve_evidence"),
    "split_documents": ("rag_service", "split_documents"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attribute = target
    module = import_module(f".{module_name}", __name__)
    value = getattr(module, attribute) if attribute is not None else module
    globals()[name] = value
    return value
