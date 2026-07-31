"""RAG service - ports and adapts the original src/ modules for FastAPI."""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Tuple

from langchain_classic.embeddings import HuggingFaceEmbeddings
from langchain_classic.memory import ConversationBufferMemory
from langchain_classic.prompts import PromptTemplate
from langchain_classic.schema import Document
from langchain_classic.text_splitter import RecursiveCharacterTextSplitter
from langchain_classic.vectorstores import Chroma
from PyPDF2 import PdfReader

from app.config import get_settings
from app.database import get_chroma_client, get_user_collection_name
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()

# Prompt templates (from src/prompts.py)
SYSTEM_PROMPT = """You are a helpful AI assistant that answers questions exclusively based on the content of uploaded PDF documents.

Rules you must always follow:
1. Answer ONLY using the retrieved document context provided below. Do not use any outside knowledge.
2. If the answer cannot be found in the retrieved context, respond with exactly this phrase: "I couldn't find that information in the uploaded documents."
3. Never fabricate, infer, or hallucinate facts, statistics, names, or citations.
4. Always reference the specific source file and page number when you use information from the documents.
5. Be concise, precise, and structured. Use bullet points or numbered lists where they improve clarity."""

CONDENSE_QUESTION_TEMPLATE = """Given the following conversation and a follow-up question, \
rephrase the follow-up question to be a standalone question, in its original language.

Chat History:
{chat_history}

Follow-Up Input: {question}

Standalone question:"""

CONDENSE_QUESTION_PROMPT = PromptTemplate.from_template(CONDENSE_QUESTION_TEMPLATE)

QA_TEMPLATE = """{system_prompt}

Retrieved context:
{context}

Question: {question}

Answer (citing source file and page number):"""

QA_PROMPT = PromptTemplate.from_template(QA_TEMPLATE)


# Embeddings (from src/embeddings.py)
_embeddings_instance: Optional[HuggingFaceEmbeddings] = None


def get_embeddings() -> HuggingFaceEmbeddings:
    """Get or create the HuggingFace embedding model (singleton)."""
    global _embeddings_instance

    if _embeddings_instance is None:
        logger.info("Loading embedding model: {}", _settings.embedding_model)
        _embeddings_instance = HuggingFaceEmbeddings(
            model_name=_settings.embedding_model,
            model_kwargs={"device": "cpu"},
            encode_kwargs={"normalize_embeddings": True},
        )
        logger.info("Embedding model loaded successfully.")
    return _embeddings_instance


# Splitter (from src/splitter.py)
def get_splitter(
    chunk_size: int = 1000,
    chunk_overlap: int = 200,
) -> RecursiveCharacterTextSplitter:
    """Create a RecursiveCharacterTextSplitter with standard parameters."""
    return RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        length_function=len,
        separators=["\n\n", "\n", ".", " ", ""],
    )


def split_documents(documents: List[Document]) -> List[Document]:
    """Split documents into overlapping chunks."""
    splitter = get_splitter()
    chunks = splitter.split_documents(documents)
    return chunks


# Loader (from src/loader.py)
def load_pdf(file_path: Path) -> List[Document]:
    """Extract text and metadata from a single PDF file."""
    try:
        reader = PdfReader(str(file_path))
    except Exception as exc:
        raise ValueError(
            f"Failed to parse '{file_path.name}'. "
            f"The file may be corrupted or password-protected."
        ) from exc

    if reader.is_encrypted:
        raise ValueError(
            f"Failed to parse '{file_path.name}'. "
            f"The file may be corrupted or password-protected."
        )

    documents: List[Document] = []
    for page_num, page in enumerate(reader.pages):
        text = page.extract_text()
        if text and text.strip():
            doc = Document(
                page_content=text.strip(),
                metadata={"source": file_path.name, "page": page_num},
            )
            documents.append(doc)

    logger.info(
        "Loaded %s — %d pages extracted.",
        file_path.name,
        len(documents),
    )
    return documents


def load_pdfs(file_paths: List[Path]) -> Tuple[List[Document], List[str]]:
    """Load multiple PDFs and return documents plus error messages."""
    all_docs: List[Document] = []
    errors: List[str] = []

    for path in file_paths:
        try:
            docs = load_pdf(path)
            all_docs.extend(docs)
        except ValueError as e:
            errors.append(str(e))
            logger.error("Failed to load %s: %s", path.name, e)

    return all_docs, errors


# Retriever (from src/retriever.py)
def get_retriever(vectorstore: Chroma, k: Optional[int] = None):
    """Configure the vector store as a similarity retriever."""
    if k is None:
        k = _settings.retrieval_k
    return vectorstore.as_retriever(
        search_type="similarity",
        search_kwargs={"k": k},
    )


def retrieve_documents(
    vectorstore: Chroma, query: str, k: Optional[int] = None
) -> Tuple[List[Document], str]:
    """Retrieve relevant documents for a query."""
    retriever = get_retriever(vectorstore, k)
    docs = retriever.get_relevant_documents(query)

    if not docs:
        logger.info("No relevant documents found for query.")
        return [], ""

    context_parts: List[str] = []
    for i, doc in enumerate(docs):
        source = doc.metadata.get("source", "unknown")
        page = doc.metadata.get("page", "unknown")
        context_parts.append(
            f"[Source: {source}, Page: {int(page) + 1}]\n{doc.page_content}"
        )

    context = "\n\n".join(context_parts)
    logger.info("Retrieved %d documents for query.", len(docs))
    return docs, context


# Memory (from src/memory.py)
def get_memory() -> ConversationBufferMemory:
    """Create a ConversationBufferMemory instance."""
    return ConversationBufferMemory(
        return_messages=True,
        memory_key="chat_history",
        output_key="answer",
    )


def clear_memory(memory: ConversationBufferMemory) -> None:
    """Clear all conversation history from the memory buffer."""
    memory.clear()


# Vector store operations (from src/vectordb.py)
def create_user_vectorstore(
    user_id: str,
    chunks: List[Document],
    embeddings: HuggingFaceEmbeddings,
) -> Chroma:
    """Create a new Chroma vector store for a user."""
    collection_name = get_user_collection_name(user_id)
    client = get_chroma_client()

    logger.info(
        "Creating vectorstore for user %s with %d chunks in collection '%s'.",
        user_id,
        len(chunks),
        collection_name,
    )

    vectorstore = Chroma.from_documents(
        documents=chunks,
        embedding=embeddings,
        client=client,
        collection_name=collection_name,
    )
    logger.info("Vectorstore created successfully for user %s.", user_id)
    return vectorstore


def load_user_vectorstore(
    user_id: str,
    embeddings: HuggingFaceEmbeddings,
) -> Optional[Chroma]:
    """Load an existing Chroma vector store for a user."""
    collection_name = get_user_collection_name(user_id)
    client = get_chroma_client()

    try:
        client.get_collection(collection_name)
    except ValueError:
        logger.warning("Collection '%s' does not exist for user %s.", collection_name, user_id)
        return None

    logger.info("Loading vectorstore for user %s from collection '%s'.", user_id, collection_name)
    vectorstore = Chroma(
        client=client,
        collection_name=collection_name,
        embedding_function=embeddings,
    )
    return vectorstore


def add_documents_to_vectorstore(vectorstore: Chroma, chunks: List[Document]) -> None:
    """Add new document chunks to an existing vector store."""
    logger.info("Adding %d chunks to vectorstore.", len(chunks))
    vectorstore.add_documents(chunks)
    logger.info("Chunks added successfully.")


def delete_user_vectorstore(user_id: str) -> None:
    """Delete a user's ChromaDB collection."""
    collection_name = get_user_collection_name(user_id)
    client = get_chroma_client()
    try:
        client.delete_collection(collection_name)
        logger.info("Deleted vectorstore for user %s.", user_id)
    except ValueError:
        logger.warning("Vectorstore for user %s not found.", user_id)


def file_exists_in_vectorstore(filename: str, vectorstore: Chroma) -> bool:
    """Check if documents from a given file already exist in the vector store."""
    try:
        results = vectorstore.get(
            where={"source": filename}, limit=1
        )
        return len(results.get("ids", [])) > 0
    except Exception:
        return False