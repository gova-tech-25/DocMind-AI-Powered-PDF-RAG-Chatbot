"""Document upload, indexing, and retryable cleanup."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional
from unicodedata import category
from uuid import NAMESPACE_URL, uuid4, uuid5

from anyio import CancelScope, to_thread
from beanie import PydanticObjectId
from fastapi import UploadFile
from filelock import FileLock, Timeout
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from app.config import get_settings
from app.core.exceptions import DocumentFailure
from app.database import get_chroma_client, get_user_collection_name
from app.models import DocumentMeta, DocumentStatus, User
from app.services.rag_service import get_embeddings, get_user_collection, read_pdf_pages, split_documents
from app.utils.logging import get_logger

if TYPE_CHECKING:
    from langchain_core.documents import Document

logger = get_logger(__name__)
_settings = get_settings()
_COPY_BYTES = 64 * 1024
_MAX_INDEX_BATCH = 128


def safe_filename(name: str | None) -> str:
    if (not name or not name.strip() or len(name) > 255 or name in {".", ".."}
            or any(char in '<>:"/\\|?*' or category(char) in {"Cc", "Cf"} for char in name)):
        raise DocumentFailure("invalid_filename")
    return name


class RetrievalDocument(BaseModel):
    id: PydanticObjectId = Field(alias="_id")
    filename: str
    original_filename: str


class DocumentService:
    def __init__(self):
        self.upload_dir = Path(_settings.upload_dir)
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    def _user_directory(self, user_id: str) -> Path:
        root = self.upload_dir.resolve()
        directory = root / safe_filename(user_id)
        if directory.resolve() != directory:
            raise DocumentFailure("upload_failed")
        return directory

    def _document_path(self, document: DocumentMeta) -> Path:
        directory = self._user_directory(document.user_id)
        path = directory / safe_filename(document.filename)
        if path.is_symlink() or path.resolve().parent != directory:
            raise DocumentFailure("upload_failed")
        return path

    @contextmanager
    def _claim(self, document_id: str):
        # Shared, reusable lock files avoid an unlink/recreate race on POSIX.
        lock_dir = self.upload_dir / ".operation-locks"
        stripe = sha256(document_id.encode()).hexdigest()[:4]
        try:
            lock_dir.mkdir(parents=True, exist_ok=True)
            lock = FileLock(lock_dir / f"{stripe}.lock")
            lock.acquire(timeout=0)
        except Timeout:
            raise DocumentFailure("operation_active", document_id=document_id) from None
        except OSError:
            raise DocumentFailure("upload_failed", document_id=document_id) from None
        try:
            yield
        finally:
            lock.release()

    @staticmethod
    def _discard_upload(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not remove incomplete upload ({})", type(exc).__name__)

    async def save_upload_file(self, upload_file: UploadFile, user_id: str) -> tuple[Path, int]:
        name = safe_filename(upload_file.filename)
        if Path(name).suffix.lower() != ".pdf" or ".pdf" not in _settings.allowed_extensions:
            raise DocumentFailure("invalid_extension")

        limit = _settings.max_file_size_mb * 1024 * 1024
        if upload_file.size is not None and upload_file.size > limit:
            raise DocumentFailure("file_too_large")
        directory = self._user_directory(user_id)
        path = directory / f"{uuid4().hex}.pdf"
        staged = path.with_suffix(".part")
        created = False
        try:
            head = await upload_file.read(5)
            if not head:
                raise DocumentFailure("empty_pdf")
            if head != b"%PDF-":
                raise DocumentFailure("invalid_pdf")
            size = len(head)
            if size > limit:
                raise DocumentFailure("file_too_large")
            directory.mkdir(parents=True, exist_ok=True)
            with staged.open("xb") as target:
                created = True
                target.write(head)
                while chunk := await upload_file.read(min(_COPY_BYTES, limit - size + 1)):
                    size += len(chunk)
                    if size > limit:
                        raise DocumentFailure("file_too_large")
                    target.write(chunk)
            staged.replace(path)
        except OSError as exc:
            logger.warning("Could not save PDF upload ({})", type(exc).__name__)
            raise DocumentFailure("upload_failed") from None
        finally:
            if created:
                self._discard_upload(staged)

        return path, size

    @staticmethod
    def _extract(path: Path) -> tuple[list[Document], int]:
        pages, page_count = read_pdf_pages(path)
        if not page_count:
            raise DocumentFailure("empty_pdf")
        if not pages:
            raise DocumentFailure("no_extractable_text")
        return pages, page_count

    @staticmethod
    def _remove_vectors(document: DocumentMeta) -> None:
        collection = get_user_collection(document.user_id)
        if collection is None:
            return
        where = {"source": document.filename}
        collection.delete(where=where)
        if collection.get(where=where, limit=1, include=[])["ids"]:
            raise RuntimeError("Document vectors remain after cleanup")

    @staticmethod
    def _write_index(document: DocumentMeta, pages: list[Document], replace: bool) -> int:
        chunks = split_documents(pages)
        embeddings = get_embeddings()
        client = get_chroma_client()
        collection = client.get_or_create_collection(
            get_user_collection_name(document.user_id), embedding_function=None,
        )
        where = {"source": document.filename}
        if replace:
            collection.delete(where=where)

        ids = [uuid5(NAMESPACE_URL, f"docmind:{document.id}:{index}").hex for index in range(len(chunks))]
        batch_size = min(_MAX_INDEX_BATCH, client.get_max_batch_size())
        for start in range(0, len(chunks), batch_size):
            end = start + batch_size
            batch = chunks[start:end]
            texts = [chunk.page_content for chunk in batch]
            collection.upsert(
                ids=ids[start:end],
                documents=texts,
                embeddings=embeddings.embed_documents(texts),
                metadatas=[{
                    **chunk.metadata,
                    "source": document.filename,
                    "original_source": document.original_filename,
                } for chunk in batch],
            )

        indexed = collection.get(where=where, include=[])["ids"]
        if not ids or set(indexed) != set(ids):
            raise RuntimeError("Document index verification failed")
        return len(ids)

    async def _process(
        self, document: DocumentMeta, *, replace: bool, extracted: tuple[list[Document], int] | None = None,
    ) -> DocumentMeta:
        document.status = DocumentStatus.PROCESSING
        document.chunk_count = 0
        document.processed_at = None
        document.error_code = None
        document.error_message = None
        await document.save()

        try:
            if extracted is None:
                extracted = await to_thread.run_sync(self._extract, self._document_path(document))
            pages, document.page_count = extracted
            document.chunk_count = await to_thread.run_sync(self._write_index, document, pages, replace)
        except Exception as exc:
            code = exc.code if isinstance(exc, DocumentFailure) else "indexing_failed"
            logger.warning("PDF processing failed ({})", type(exc).__name__)
            failure = DocumentFailure(code, document_id=str(document.id), state=DocumentStatus.ERROR)
            document.status = DocumentStatus.ERROR
            document.chunk_count = 0
            document.error_code = failure.code
            document.error_message = failure.message
            await document.save()
            raise failure from None

        document.status = DocumentStatus.READY
        document.processed_at = datetime.now(timezone.utc)
        await document.save()
        return document

    async def upload_and_process(self, upload_file: UploadFile, user: User) -> DocumentMeta:
        filename = safe_filename(upload_file.filename)
        path, size = await self.save_upload_file(upload_file, str(user.id))

        try:
            extracted = await to_thread.run_sync(self._extract, path)
        except BaseException:
            self._discard_upload(path)
            raise

        document = DocumentMeta(
            id=PydanticObjectId(),
            user_id=str(user.id),
            filename=path.name,
            original_filename=filename,
            storage_path=str(path),
            file_size=size,
            page_count=extracted[1],
            chunk_count=0,
            mime_type="application/pdf",
            vectorstore_collection=get_user_collection_name(str(user.id)),
        )
        inserted = False
        try:
            with CancelScope(shield=True), self._claim(str(document.id)):
                try:
                    await document.insert()
                except PyMongoError:
                    # An acknowledgement can be lost after MongoDB accepts the row.
                    # Keep the valid PDF when storage cannot confirm the outcome.
                    try:
                        inserted = await self.get_document(str(document.id), user) is not None
                    except PyMongoError:
                        inserted = True
                    raise DocumentFailure("storage_unconfirmed") from None
                inserted = True
                return await self._process(document, replace=False, extracted=extracted)
        finally:
            if not inserted:
                self._discard_upload(path)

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
        if not PydanticObjectId.is_valid(document_id):
            return None
        return await DocumentMeta.find_one(
            DocumentMeta.id == PydanticObjectId(document_id),
            DocumentMeta.user_id == str(user.id),
        )

    async def get_ready_documents_for_retrieval(self, user_id: str) -> dict[str, RetrievalDocument]:
        """Map a user's READY source keys to their public citation metadata."""
        documents = await DocumentMeta.find(
            DocumentMeta.user_id == user_id,
            DocumentMeta.status == DocumentStatus.READY,
        ).project(RetrievalDocument).to_list()
        return {doc.filename: doc for doc in documents}

    async def _current(self, document: DocumentMeta) -> DocumentMeta:
        current = await DocumentMeta.find_one(
            DocumentMeta.id == document.id, DocumentMeta.user_id == document.user_id,
        )
        if current is None:
            raise DocumentFailure("document_not_found")
        return current

    async def delete_document(self, document: DocumentMeta) -> None:
        """Withdraw from retrieval before touching the index or PDF."""
        with CancelScope(shield=True), self._claim(str(document.id)):
            current = await self._current(document)
            current.status = DocumentStatus.DELETING
            current.error_code = None
            current.error_message = None
            await current.save()

            try:
                await to_thread.run_sync(self._remove_vectors, current)
                path = self._document_path(current)
                await to_thread.run_sync(lambda: path.unlink(missing_ok=True))
                await to_thread.run_sync(lambda: path.with_suffix(".part").unlink(missing_ok=True))
            except Exception as exc:
                logger.warning("Document cleanup failed ({})", type(exc).__name__)
                failure = DocumentFailure("cleanup_failed", document_id=str(current.id), state=DocumentStatus.DELETING)
                current.error_code = failure.code
                current.error_message = failure.message
                await current.save()
                raise failure from None

            await current.delete()

    async def reprocess_document(self, document: DocumentMeta) -> DocumentMeta:
        """Replace only this document's index, even after a previous interruption."""
        with CancelScope(shield=True), self._claim(str(document.id)):
            current = await self._current(document)
            if current.status == DocumentStatus.DELETING:
                raise DocumentFailure("deletion_pending", document_id=str(current.id), state=current.status)
            return await self._process(current, replace=True)


document_service = DocumentService()
