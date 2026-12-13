"""RAG service - ports and adapts the original src/ modules for FastAPI."""

from __future__ import annotations

import json
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from threading import Lock
from typing import List, Optional, Tuple, TYPE_CHECKING

from chromadb.errors import NotFoundError
from langchain_community.vectorstores.chroma import Chroma
from langchain_core.documents import Document
from pypdf import PdfReader

from app.config import get_settings
from app.core.exceptions import DocumentFailure
from app.database import get_chroma_client, get_user_collection_name
from app.core.citations import SourceCitation
from app.utils.logging import get_logger

if TYPE_CHECKING:
    from chromadb.api.models.Collection import Collection
    from langchain_huggingface import HuggingFaceEmbeddings
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    from app.core.retrieval_types import RetrievalDocument

logger = get_logger(__name__)

_settings = get_settings()

# Embeddings (from src/embeddings.py)
_embeddings_instance: Optional[HuggingFaceEmbeddings] = None
_embeddings_lock = Lock()


def embeddings_ready() -> bool:
    return _embeddings_instance is not None


def get_embeddings() -> HuggingFaceEmbeddings:
    """Get or create the HuggingFace embedding model (singleton)."""
    global _embeddings_instance

    with _embeddings_lock:
        if _embeddings_instance is None:
            from langchain_huggingface import HuggingFaceEmbeddings

            logger.info("Loading the configured CPU embedding model")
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
) -> "RecursiveCharacterTextSplitter":
    """Create a RecursiveCharacterTextSplitter with standard parameters."""
    from langchain_text_splitters import RecursiveCharacterTextSplitter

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
def read_pdf_stream(source, source_name: str) -> tuple[list[Document], int]:
    """Extract page text from an already authorized seekable PDF stream."""
    try:
        signature = source.read(5)
        if not signature:
            raise DocumentFailure("empty_pdf")
        if signature != b"%PDF-":
            raise DocumentFailure("invalid_pdf")
        source.seek(0)
        reader = PdfReader(source)
        if reader.is_encrypted:
            raise DocumentFailure("encrypted_pdf")
        page_count = len(reader.pages)
        documents = []
        for index, page in enumerate(reader.pages):
            text = page.extract_text()
            if text and text.strip():
                documents.append(Document(
                    page_content=text.strip(),
                    metadata={"source": source_name, "page": index},
                ))
    except DocumentFailure:
        raise
    except FileNotFoundError:
        raise DocumentFailure("missing_pdf") from None
    except OSError:
        raise DocumentFailure("upload_failed") from None
    except Exception:
        raise DocumentFailure("invalid_pdf") from None
    return documents, page_count


def read_pdf_pages(file_path: Path) -> tuple[list[Document], int]:
    """Extract readable pages and the original page count in one PDF pass."""
    try:
        with file_path.open("rb") as source:
            return read_pdf_stream(source, file_path.name)
    except FileNotFoundError:
        raise DocumentFailure("missing_pdf") from None
    except OSError:
        raise DocumentFailure("upload_failed") from None


def load_pdf(file_path: Path) -> list[Document]:
    """Extract text and zero-based page metadata from a PDF."""
    documents, _ = read_pdf_pages(file_path)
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


class EvidenceUnavailable(RuntimeError):
    """The vector store or embedding model could not serve a search."""


@dataclass(frozen=True)
class Evidence:
    source_id: str
    chunk_id: str
    document_id: str
    filename: str
    page: int
    text: str
    rank: int
    distance: float | None

    def citation(self) -> SourceCitation:
        return SourceCitation(
            source_id=self.source_id,
            chunk_id=self.chunk_id,
            document_id=self.document_id,
            file=self.filename,
            page=self.page,
            rank=self.rank,
            score=self.distance,
            excerpt=" ".join(self.text.split())[:300] or None,
        )


def get_user_collection(user_id: str) -> Collection | None:
    """Open the existing per-user Chroma collection without creating one."""
    try:
        return get_chroma_client().get_collection(get_user_collection_name(user_id))
    except NotFoundError:
        return None
    except Exception as exc:
        logger.warning("Could not open the search collection ({})", type(exc).__name__)
        raise EvidenceUnavailable("Document search is temporarily unavailable.") from None


def retrieve_evidence(
    collection: Collection,
    question: str,
    ready_documents: dict[str, RetrievalDocument],
    k: int,
) -> list[Evidence]:
    """Read Chroma IDs, distances and passages in one ranked similarity query."""
    if not ready_documents:
        return []

    try:
        vector = get_embeddings().embed_query(question)
        matches = collection.query(
            query_embeddings=[vector],
            n_results=k,
            where={"source": {"$in": list(ready_documents)}},
            include=["documents", "metadatas", "distances"],
        )
    except Exception as exc:
        logger.warning("Document search failed ({})", type(exc).__name__)
        raise EvidenceUnavailable("Document search is temporarily unavailable.") from None

    evidence = []
    hits = zip(matches["ids"][0], matches["documents"][0], matches["metadatas"][0], matches["distances"][0])
    for rank, (chunk_id, text, metadata, distance) in enumerate(hits, start=1):
        metadata = metadata or {}
        doc = ready_documents.get(metadata.get("source"))
        if not doc or not text or not text.strip():
            continue
        try:
            page = int(metadata["page"]) + 1
            filename = SourceCitation.filename_only(doc.original_filename)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if page < 1:
            continue

        evidence.append(Evidence(
            source_id=f"S{len(evidence) + 1}",
            chunk_id=chunk_id,
            document_id=str(doc.id),
            filename=filename,
            page=page,
            text=text,
            rank=rank,
            distance=float(distance) if distance is not None and isfinite(distance) else None,
        ))
    return evidence


def build_evidence_context(evidence: list[Evidence]) -> str:
    """Encode free-form values so PDF text cannot create a new evidence block."""
    return "\n\n".join(
        f"Source ID: {item.source_id}\n"
        f"Document: {json.dumps(item.filename, ensure_ascii=False)}\n"
        f"Page: {item.page}\n"
        f"Content: {json.dumps(item.text, ensure_ascii=False)}"
        for item in evidence
    )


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
    except Exception:  # ponytail: chromadb 1.x raises NotFoundError, older versions ValueError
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
    except Exception:  # ponytail: same NotFoundError-vs-ValueError drift as above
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
