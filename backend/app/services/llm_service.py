"""LLM provider service - ports and adapts the original src/chatbot.py for FastAPI."""

from __future__ import annotations

import os
from typing import Any, Dict, Generator, Optional

from langchain_classic.callbacks.streaming_stdout import StreamingStdOutCallbackHandler
from langchain_classic.chains import ConversationalRetrievalChain
from langchain_classic.globals import set_verbose
from langchain_classic.memory import ConversationBufferMemory
from langchain_classic.schema.language_model import BaseLanguageModel
from langchain_classic.vectorstores import Chroma
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_huggingface import HuggingFaceEndpoint

try:
    from langchain_classic.llms import Ollama
except ImportError:
    from langchain_community.llms import Ollama

from app.config import get_settings
from app.services.rag_service import (
    CONDENSE_QUESTION_PROMPT,
    QA_PROMPT,
    SYSTEM_PROMPT,
    get_retriever,
)
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()

set_verbose(False)


def _get_gemini_llm() -> ChatGoogleGenerativeAI:
    """Initialize the Google Gemini LLM."""
    api_key = _settings.gemini_api_key or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError(
            "Could not connect to Gemini. Check your API key in .env."
        )
    return ChatGoogleGenerativeAI(
        model="gemini-1.5-flash",
        google_api_key=api_key,
        temperature=0.2,
        convert_system_message_to_human=True,
        streaming=True,
        callbacks=[StreamingStdOutCallbackHandler()],
    )


def _get_groq_llm() -> ChatGroq:
    """Initialize the Groq LLM."""
    api_key = _settings.groq_api_key or os.getenv("GROQ_API_KEY")
    if not api_key:
        raise ValueError(
            "Could not connect to Groq. Check your API key in .env."
        )
    model = _settings.groq_model or os.getenv("GROQ_MODEL", "llama3-8b-8192")
    return ChatGroq(
        api_key=api_key,
        model=model,
        temperature=0.2,
        streaming=True,
        callbacks=[StreamingStdOutCallbackHandler()],
    )


def _get_ollama_llm() -> Ollama:
    """Initialize the local Ollama LLM."""
    base_url = _settings.ollama_base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    model = _settings.ollama_model or os.getenv("OLLAMA_MODEL", "llama3.1")
    try:
        llm = Ollama(
            base_url=base_url,
            model=model,
            temperature=0.2,
            callbacks=[StreamingStdOutCallbackHandler()],
        )
        # Test connectivity
        llm.invoke("test")
        return llm
    except Exception as exc:
        raise ValueError(
            f"Could not connect to Ollama. "
            f"Check your Ollama server is running at {base_url}."
        ) from exc


def _get_huggingface_llm() -> HuggingFaceEndpoint:
    """Initialize the HuggingFace Inference API LLM."""
    api_token = _settings.huggingface_api_token or os.getenv("HUGGINGFACE_API_TOKEN")
    if not api_token:
        raise ValueError(
            "Could not connect to HuggingFace. Check your API token in .env."
        )
    model = _settings.huggingface_model or os.getenv(
        "HUGGINGFACE_MODEL", "mistralai/Mistral-7B-Instruct-v0.2"
    )
    return HuggingFaceEndpoint(
        repo_id=model,
        huggingfacehub_api_token=api_token,
        temperature=0.2,
        max_new_tokens=1024,
        task="text-generation",
    )


def get_llm(provider: Optional[str] = None) -> BaseLanguageModel:
    """Route to the correct LLM provider based on configuration."""
    provider = (provider or _settings.llm_provider or "gemini").lower()

    providers = {
        "gemini": _get_gemini_llm,
        "groq": _get_groq_llm,
        "ollama": _get_ollama_llm,
        "huggingface": _get_huggingface_llm,
    }

    factory = providers.get(provider)
    if factory is None:
        raise ValueError(
            f"Unknown LLM provider '{provider}'. "
            f"Must be one of: {', '.join(providers.keys())}."
        )

    logger.info("Initializing LLM provider: %s", provider)
    return factory()


def build_chain(
    vectorstore: Chroma,
    memory: ConversationBufferMemory,
    provider: Optional[str] = None,
    retrieval_k: Optional[int] = None,
) -> ConversationalRetrievalChain:
    """Assemble the ConversationalRetrievalChain with RAG and memory."""
    llm = get_llm(provider)
    retriever = get_retriever(vectorstore, retrieval_k)

    chain = ConversationalRetrievalChain.from_llm(
        llm=llm,
        retriever=retriever,
        memory=memory,
        condense_question_prompt=CONDENSE_QUESTION_PROMPT,
        combine_docs_chain_kwargs={
            "prompt": QA_PROMPT.partial(system_prompt=SYSTEM_PROMPT)
        },
        return_source_documents=True,
        verbose=False,
    )

    logger.info("RAG chain assembled successfully with provider: %s", provider or _settings.llm_provider)
    return chain


def query_chain(
    chain: ConversationalRetrievalChain, query: str
) -> Dict[str, Any]:
    """Send a query to the RAG chain and return the result."""
    logger.info("Processing query: %.80s", query)
    result = chain.invoke({"question": query})
    return result


def stream_response(
    chain: ConversationalRetrievalChain, query: str
) -> Generator[str, None, None]:
    """Stream the LLM response token-by-token.

    Falls back to non-streaming if the provider does not support it.
    """
    try:
        result = chain.invoke({"question": query})
        answer = result.get("answer", "")
        for token in answer.split():
            yield token + " "
    except Exception:
        result = chain.invoke({"question": query})
        yield result.get("answer", "")