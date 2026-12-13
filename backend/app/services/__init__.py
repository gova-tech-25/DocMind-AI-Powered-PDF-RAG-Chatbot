"""Lazy service exports that keep auth imports independent of the model stack."""

from __future__ import annotations

from importlib import import_module

_EXPORTS = {
    "llm_service": ("llm_service", None),
    "provider_config": ("provider_config", None),
    "rag_service": ("rag_service", None),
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
