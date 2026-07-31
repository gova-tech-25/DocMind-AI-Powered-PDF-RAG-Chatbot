"""Document service for file upload, processing, and management."""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import List, Optional

from fastapi import UploadFile

from app.config import get_settings
from app.database import init_mongodb
from app.models import DocumentMeta, DocumentStatus, User
from app.services.rag_service import (
    add_documents_to_vectorstore,
    create_user_vectorstore,
    file_exists_in_vectorstore,
    get_embeddings,
    load_pdfs,
    load_user_vectorstore,
    split_documents,
)
from app.services.vector_service import vector_service
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()


class DocumentService:
    """Service for managing document uploads and processing."""

    def __init__(self):
        self.upload_dir = Path(_settings.upload_dir)
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    async def save_upload_file(
        self,
        upload_file: UploadFile,
        user_id: str,
    ) -> tuple[Path, int]:
        """Save uploaded file to disk and return path and size."""
        # Generate unique filename to avoid conflicts
        file_ext = Path(upload_file.filename).suffix.lower()
        unique_filename = f"{uuid.uuid4().hex}{file_ext}"
        user_upload_dir = self.upload_dir / user_id
        user_upload_dir.mkdir(parents=True, exist_ok=True)
        file_path = user_upload_dir / unique_filename

        # Save file
        size = 0
        with open(file_path, "wb") as buffer:
            while chunk := await upload_file.read(8192):
                size += len(chunk)
                buffer.write(chunk)

        # Validate file size
        max_size = _settings.max_file_size_mb * 1024 * 1024
        if size > max_size:
            file_path.unlink(missing_ok=True)
            raise ValueError(f"File size exceeds maximum allowed ({_settings.max_file_size_mb}MB)")

        # Validate extension
        if file_ext not in _settings.allowed_extensions:
            file_path.unlink(missing_ok=True)
            raise ValueError(f"File type not allowed. Allowed: {_settings.allowed_extensions}")

        return file_path, size

    async def create_document_record(
        self,
        user: User,
        original_filename: str,
        stored_filename: str,
        file_path: Path,
        file_size: int,
    ) -> DocumentMeta:
        """Create document metadata record in MongoDB."""
        # Get page count from PDF
        from PyPDF2 import PdfReader
        try:
            reader = PdfReader(str(file_path))
            page_count = len(reader.pages)
        except Exception:
            page_count = 0

        doc = DocumentMeta(
            user_id=str(user.id),
            filename=stored_filename,
            original_filename=original_filename,
            file_size=file_size,
            page_count=page_count,
            chunk_count=0,
            mime_type="application/pdf",
            storage_path=str(file_path),
            vectorstore_collection=vector_service.get_collection_name(str(user.id)),
            status=DocumentStatus.UPLOADING,
        )
        await doc.insert()
        return doc

    async def process_document(self, document: DocumentMeta, user: User) -> DocumentMeta:
        """Process a document: load, split, embed, and store in vector DB."""
        try:
            document.status = DocumentStatus.PROCESSING
            await document.save()

            # Load PDF
            file_path = Path(document.storage_path)
            docs, errors = load_pdfs([file_path])

            if errors:
                raise ValueError(f"Failed to load PDF: {errors[0]}")

            if not docs:
                raise ValueError("No text could be extracted from the PDF")

            # Split into chunks
            chunks = split_documents(docs)

            # Get embeddings
            embeddings = get_embeddings()

            # Get or create user's vector store
            vectorstore = load_user_vectorstore(str(user.id), embeddings)

            if vectorstore is None:
                # Create new vector store
                vectorstore = create_user_vectorstore(str(user.id), chunks, embeddings)
            else:
                # Add to existing vector store (skip duplicates)
                new_chunks = [
                    c for c in chunks
                    if not file_exists_in_vectorstore(c.metadata.get("source", ""), vectorstore)
                ]
                if new_chunks:
                    add_documents_to_vectorstore(vectorstore, new_chunks)

            # Update document record
            document.chunk_count = len(chunks)
            document.status = DocumentStatus.READY
            document.processed_at = document.created_at.__class__.utcnow()
            await document.save()

            logger.info("Document %s processed successfully: %d chunks", document.id, len(chunks))
            return document

        except Exception as e:
            logger.error("Failed to process document %s: %s", document.id, e)
            document.status = DocumentStatus.ERROR
            document.error_message = str(e)
            await document.save()
            raise

    async def upload_and_process(
        self,
        upload_file: UploadFile,
        user: User,
    ) -> DocumentMeta:
        """Upload and process a single PDF file."""
        # Save file
        file_path, file_size = await self.save_upload_file(upload_file, str(user.id))

        # Create document record
        document = await self.create_document_record(
            user=user,
            original_filename=upload_file.filename,
            stored_filename=file_path.name,
            file_path=file_path,
            file_size=file_size,
        )

        # Process in background (for now, process synchronously)
        # TODO: Use background tasks or Celery for async processing
        await self.process_document(document, user)

        return document

    async def get_user_documents(
        self,
        user: User,
        page: int = 1,
        page_size: int = 20,
        status: Optional[DocumentStatus] = None,
    ) -> tuple[List[DocumentMeta], int]:
        """Get paginated list of user's documents."""
        query = DocumentMeta.find(DocumentMeta.user_id == str(user.id))

        if status:
            query = query.find(DocumentMeta.status == status)

        total = await query.count()
        documents = await query.sort(-DocumentMeta.created_at).skip((page - 1) * page_size).limit(page_size).to_list()

        return documents, total

    async def get_document(self, document_id: str, user: User) -> Optional[DocumentMeta]:
        """Get a specific document by ID."""
        doc = await DocumentMeta.get(document_id)
        if doc and doc.user_id == str(user.id):
            return doc
        return None

    async def delete_document(self, document: DocumentMeta, user: User) -> bool:
        """Delete a document and its file."""
        # Delete file from disk
        file_path = Path(document.storage_path)
        if file_path.exists():
            file_path.unlink()

        # Delete from vector store (would need to remove specific chunks)
        # For now, we'll leave vectors in place - could implement selective deletion

        # Delete from MongoDB
        await document.delete()
        logger.info("Document %s deleted by user %s", document.id, user.id)
        return True

    async def reprocess_document(self, document: DocumentMeta, user: User) -> DocumentMeta:
        """Reprocess a document (e.g., after fixing errors)."""
        document.status = DocumentStatus.UPLOADING
        document.error_message = None
        await document.save()

        return await self.process_document(document, user)


document_service = DocumentService()