"""Owner-bound local dense indexes. SQLite READY is fenced after verification."""

import asyncio
import hashlib
import json
import math
import os
from threading import Lock
from uuid import NAMESPACE_URL, uuid5

import chromadb
from chromadb.config import Settings as ChromaSettings
from chromadb.errors import NotFoundError
from fastapi import HTTPException
from langchain_core.documents import Document
from anyio import CancelScope

from app.core.admission import rejection
from app.core.exceptions import DocumentFailure
from app.core.resource_admission import ResourceAdmission
from app.ownership import OwnerType, ResourceKind, namespace, not_found, require_identity
from app.services.pdf_parser import PDFParser
from app.services.rag_service import get_splitter, pdf_documents
from app.sessions.quotas import QuotaExceeded, index_budget, quota_error
from app.sessions.repository import SessionStoreUnavailable, timestamp
from app.sessions.resources import SelectionRepository


MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
DIMENSIONS = 384
BATCH = 32
MAX_CHUNKS = 4096
CONFIG = {"schema": 1, "model": MODEL, "revision": REVISION, "dimensions": DIMENSIONS,
          "normalized": True, "splitter": "recursive-characters", "chunk_size": 1000,
          "overlap": 200, "distance": "l2", "page_base": 0}
FINGERPRINT = "v1_" + hashlib.sha256(json.dumps(CONFIG, sort_keys=True).encode()).hexdigest()


class IndexUnavailable(RuntimeError):
    pass


class IndexMissing(IndexUnavailable):
    pass


def _identifiers(document_id, count):
    return [uuid5(NAMESPACE_URL, f"docmind:{document_id}:{index}").hex for index in range(count)]


def _check_embeddings(vectors, count):
    if len(vectors) != count:
        raise IndexUnavailable()
    for vector in vectors:
        if len(vector) != DIMENSIONS or not all(math.isfinite(value) for value in vector):
            raise IndexUnavailable()
        if not math.isclose(math.fsum(value * value for value in vector), 1.0, abs_tol=0.002):
            raise IndexUnavailable()


class SessionVectorIndex:
    def __init__(self, pdfs, settings, *, cleanup_only=False, admission=None):
        from pathlib import Path

        self.pdfs = pdfs
        self.clock = pdfs.clock
        self.root = pdfs.repository.vector_directory
        account = Path(settings.chroma_persist_dir).resolve()
        if ((not cleanup_only and settings.embedding_model != MODEL) or self.root.resolve() != self.root
                or any(a.is_relative_to(b) or b.is_relative_to(a)
                       for a, b in ((self.root, account), (self.root, pdfs.root)))):
            raise RuntimeError("Anonymous indexing requires isolated local storage and the approved model")
        self._parser = PDFParser(settings)
        self._max_chunks = settings.pdf_index_max_chunks
        self.admission = admission if admission is not None else ResourceAdmission(settings)
        self._model_lock = Lock()
        self._client = None
        self._model = None

    def _validate_root(self):
        if (self.root.resolve() != self.root or not self.root.is_dir()
                or not os.access(self.root, os.W_OK | os.X_OK)):
            raise RuntimeError("Private vector directory required")
        info = self.root.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError("Private vector directory required")

    def initialize(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        self._validate_root()
        self._client = chromadb.PersistentClient(path=str(self.root),
                                                settings=ChromaSettings(anonymized_telemetry=False))

    async def check_readiness(self) -> None:
        def probe():
            self._validate_root()
            if self._client is None:
                raise RuntimeError("Private vector client is unavailable")
            self._client.heartbeat()

        await self.pdfs._io(probe)

    async def close(self):
        if self._client is not None:
            await self.pdfs._io(self._client.close)
            self._client = None
        self._model = None

    def _embed(self, texts):
        with self._model_lock:
            if self._model is None:
                from huggingface_hub import snapshot_download
                from langchain_huggingface import HuggingFaceEmbeddings

                snapshot = snapshot_download(MODEL, revision=REVISION, local_files_only=True)
                self._model = HuggingFaceEmbeddings(
                    model_name=snapshot, model_kwargs={"device": "cpu", "local_files_only": True},
                    encode_kwargs={"normalize_embeddings": True, "batch_size": BATCH},
                )
            return self._model.embed_documents(texts)

    def _query_vector(self, question):
        vectors = self._embed([question])
        _check_embeddings(vectors, 1)
        return vectors[0]

    async def embed_question(self, question):
        from app.research.runtime import current_attempt

        attempt = current_attempt.get()
        if attempt is not None:
            return await self.pdfs._io(attempt.timed_work, "query.embed_ms", self._query_vector, question)
        vectors = await self.pdfs._io(self._embed, [question])
        _check_embeddings(vectors, 1)
        return vectors[0]

    def _scope(self, owner):
        require_identity(owner)
        if owner.owner_type is not OwnerType.SESSION:
            raise not_found()
        return namespace(owner, ResourceKind.DOCUMENT, clock=self.clock)

    def _collection(self, scope, *, create=False):
        metadata = {"owner_namespace": scope, "index_schema": 1}
        try:
            collection = self._client.get_collection(scope, embedding_function=None)
        except NotFoundError:
            if not create:
                return None
            collection = self._client.get_or_create_collection(
                scope, metadata=metadata, embedding_function=None,
            )
        configuration = collection.configuration
        if (collection.name != scope or collection.metadata != metadata
                or (configuration.get("hnsw") or {}).get("space") != CONFIG["distance"]
                or configuration.get("embedding_function") is not None):
            raise IndexUnavailable()
        return collection

    def _cleanup_collection(self, scope, *, delete=False):
        collection = self._collection(scope)
        if collection is not None and delete:
            self._client.delete_collection(scope)
            collection = self._collection(scope)
        return collection is None

    @staticmethod
    def _remove(collection, scope, document_id):
        where = {"document_id": document_id}
        collection.delete(where={"$and": [where, {"owner_namespace": scope}]})
        if collection.get(where=where, limit=1, include=[])["ids"]:
            raise IndexUnavailable()

    async def _extract(self, row, operation, disconnect):
        budget = row["budget"]
        try:
            pages, total = await self._parser.extract_async(
                lambda: self.pdfs.open_final(row), operation.cancelled, disconnect,
                text_limit=budget.characters,
            )
        except DocumentFailure as exc:
            if exc.code == "pdf_total_text_limit" and budget.characters < self._parser.max_total_characters:
                raise QuotaExceeded("text") from None
            raise
        if not total:
            raise DocumentFailure("empty_pdf")
        if not pages:
            raise DocumentFailure("no_extractable_text")
        return pdf_documents(pages, row["id"]), total

    def _chunks(self, pages, budget):
        splitter = get_splitter()
        chunks = []
        for page in pages:
            # The parser has already bounded this page. Use the same splitter
            # and cap accumulated chunks before creating another Document.
            for text in splitter.split_text(page.page_content):
                if len(chunks) == budget.units:
                    if budget.units < self._max_chunks:
                        raise quota_error(budget.unit_limit)
                    raise DocumentFailure("pdf_chunk_limit")
                chunks.append(Document(page_content=text, metadata=page.metadata))
        if not chunks or any(not chunk.page_content.strip() for chunk in chunks):
            raise IndexUnavailable()
        return chunks

    @staticmethod
    def _verify(collection, scope, document_id, count, pages, expected_chunks=None):
        if collection is None or not 1 <= count <= MAX_CHUNKS or pages < 1:
            raise IndexUnavailable()
        ids = _identifiers(document_id, count)
        # Only this document; +1 distinguishes leftovers from an exact set.
        actual = collection.get(where={"document_id": document_id}, limit=count + 1, include=[])
        if len(actual["ids"]) != count or set(actual["ids"]) != set(ids):
            raise IndexUnavailable()
        for start in range(0, count, BATCH):
            selected = ids[start:start+BATCH]
            payload = collection.get(ids=selected, include=["metadatas", "embeddings", "documents"])
            if set(payload["ids"]) != set(selected):
                raise IndexUnavailable()
            _check_embeddings(payload["embeddings"], len(selected))
            for identifier, meta, text in zip(payload["ids"], payload["metadatas"], payload["documents"], strict=True):
                index = meta.get("chunk")
                if (type(index) is not int or not 0 <= index < count or ids[index] != identifier
                        or meta.get("document_id") != document_id
                        or meta.get("owner_namespace") != scope or meta.get("index_version") != FINGERPRINT
                        or type(meta.get("page")) is not int or not 0 <= meta["page"] < pages
                        or not isinstance(text, str) or not text.strip()):
                    raise IndexUnavailable()
                if expected_chunks is not None:
                    expected = expected_chunks[index]
                    if meta["page"] != expected.metadata["page"] or text != expected.page_content:
                        raise IndexUnavailable()

    async def _state(self, operation, identifier, *, start=False, ready=None, failure=None, clock):
        def mutate(db, owner_id):
            now = timestamp(clock)
            if start:
                previous = db.execute("""SELECT index_units_charge FROM temporary_documents
                    WHERE owner_id=? AND id=? AND status IN ('processing','ready','error')
                    AND quota_document=1 AND file_size>0 AND pdf_bytes_charge=file_size""",
                    (owner_id, identifier)).fetchone()
                if previous is None:
                    raise not_found()
                budget = index_budget(db, owner_id, identifier, self.pdfs.settings,
                                      max_characters=self._parser.max_total_characters,
                                      max_chunks=self._max_chunks)
                row = db.execute("""UPDATE temporary_documents SET status='processing',
                    index_version=?, page_count=0, chunk_count=0, failure=NULL,
                    text_charge=MAX(text_charge,?), index_units_charge=MAX(index_units_charge,?),
                    updated_at=MAX(updated_at+1,?)
                    WHERE owner_id=? AND id=? RETURNING *""",
                    (FINGERPRINT, budget.characters, budget.units, now, owner_id, identifier)).fetchone()
                return {**row, "budget": budget, "prior_vectors": previous["index_units_charge"] > 0}

            status = "ready" if ready else "error"
            pages, chunks = ready or (0, 0)
            row = db.execute("""UPDATE temporary_documents SET status=?,page_count=?,chunk_count=?,
                failure=?,updated_at=MAX(updated_at+1,?)
                WHERE owner_id=? AND id=? AND status='processing' AND index_version=? RETURNING *""",
                (status, pages, chunks, failure, now, owner_id, identifier, FINGERPRINT)).fetchone()
            if row is None:
                raise not_found()
            return dict(row)
        return await operation.sqlite_write(mutate)

    @staticmethod
    async def _resize_charge(operation, identifier, *, status, characters=0, units=0):
        def resize(db, owner_id):
            updated = db.execute("""UPDATE temporary_documents SET text_charge=?,index_units_charge=?
                WHERE owner_id=? AND id=? AND status=? AND index_version=?
                AND text_charge>=? AND index_units_charge>=?""",
                (characters, units, owner_id, identifier, status, FINGERPRINT, characters, units))
            if updated.rowcount != 1:
                raise not_found()
        await operation.sqlite_write(resize)

    async def _abort_index(self, operation, identifier, failure, *, vectors):
        try:
            await self._state(operation, identifier, failure=failure, clock=self.clock)
        except HTTPException as exc:
            if exc.status_code == 404:
                return  # A final commit may have succeeded before its await failed.
            raise
        if vectors:
            await self.delete_vectors(operation, {"id": identifier})
        await self._resize_charge(operation, identifier, status="error")

    async def index_document(self, operation, identifier, *, disconnect=None):
        await self.pdfs.documents.get(await operation.checkpoint(), identifier)
        with self.pdfs.claim(identifier):
            async with self.admission.index.claim(operation.owner.owner_id, operation.cancelled):
                await operation.checkpoint()
                # Project peak Chroma overhead before changing a prior READY row.
                projected_bytes = 4 * 1024**2 + self._max_chunks * 16 * 1024
                with self.admission.disk.reserve(self.root, projected_bytes):
                    return await self._index_locked(operation, identifier, disconnect)

    async def _index_locked(self, operation, identifier, disconnect):
        from app.research.runtime import current_attempt

        attempt = current_attempt.get()
        failure = "parse"
        reservation_started = False
        row = None
        vectors_may_exist = True
        try:
            async with self.admission.parser.claim(operation.owner.owner_id, operation.cancelled):
                await operation.checkpoint()
                reservation_started = True
                row = await self._state(operation, identifier, start=True, clock=self.clock)
                vectors_may_exist = row["prior_vectors"]
                await operation.checkpoint()
                parse_start = attempt.duration_start("index.parse_ms") if attempt is not None else None
                pages, page_count = await self._extract(row, operation, disconnect)
                if attempt is not None:
                    attempt.duration_end("index.parse_ms", parse_start)
            await operation.checkpoint()
            if attempt is None:
                chunks = await self.pdfs._io(self._chunks, pages, row["budget"])
            else:
                chunks = await self.pdfs._io(attempt.timed_work, "index.chunk_ms", self._chunks, pages, row["budget"])
                publish_start = attempt.duration_start("index.publish_ms")
            embed_elapsed = 0

            def embed_batch(texts):
                started = attempt.clock()
                vectors = self._embed(texts)
                return vectors, attempt.clock() - started

            failure = "index"
            scope = self._scope(await operation.checkpoint())
            collection = await self.pdfs._io(self._collection, scope, create=True)
            await operation.checkpoint()
            await self.pdfs._io(self._remove, collection, scope, identifier)
            vectors_may_exist = False
            characters = sum(len(page.page_content) for page in pages)
            await self._resize_charge(operation, identifier, status="processing", characters=characters, units=len(chunks))
            ids = _identifiers(identifier, len(chunks))
            for start in range(0, len(chunks), BATCH):
                await operation.checkpoint()
                batch = chunks[start:start+BATCH]
                texts = [chunk.page_content for chunk in batch]
                async with self.admission.embedding.claim(operation.owner.owner_id, operation.cancelled):
                    await operation.checkpoint()
                    if attempt is None:
                        vectors = await self.pdfs._io(self._embed, texts)
                    else:
                        attempt.count("index.embed_ms", None)
                        vectors, elapsed = await self.pdfs._io(embed_batch, texts)
                        embed_elapsed += elapsed
                _check_embeddings(vectors, len(batch))
                if attempt is not None and start + len(batch) == len(chunks):
                    attempt.count("index.embed_ms", embed_elapsed)
                await operation.checkpoint()
                metadata = [{"document_id": identifier, "owner_namespace": scope,
                             "index_version": FINGERPRINT, "page": chunk.metadata["page"], "chunk": start + i}
                            for i, chunk in enumerate(batch)]
                vectors_may_exist = True  # Even a failed upsert may have written a subset.
                await self.pdfs._io(collection.upsert, ids=ids[start:start+len(batch)],
                                    embeddings=vectors, documents=texts, metadatas=metadata)
            await operation.checkpoint()
            await self.pdfs._io(self._verify, collection, scope, identifier, len(chunks), page_count, chunks)
            row = await self._state(operation, identifier, ready=(page_count, len(chunks)), clock=self.clock)
            if attempt is not None:
                attempt.duration_end("index.publish_ms", publish_start)
            return row
        except asyncio.CancelledError:
            if reservation_started:
                await self._cancel_index(operation, identifier, failure, vectors=vectors_may_exist)
            raise
        except Exception as exc:
            if row is not None:
                await self._abort_index(operation, identifier, failure, vectors=vectors_may_exist)
            if isinstance(exc, HTTPException):
                raise
            if isinstance(exc, DocumentFailure):
                raise rejection(exc.status_code, exc.code, exc.message) from None
            raise rejection(503, "index_failed", "Document indexing did not complete.") from None

    async def _cancel_index(self, operation, identifier, failure, *, vectors):
        with CancelScope(shield=True):
            try:
                await self._abort_index(operation, identifier, failure, vectors=vectors)
            except (HTTPException, SessionStoreUnavailable):
                # Terminal or unverified storage remains charged for cleanup.
                pass

    async def delete_vectors(self, operation, row):
        scope = self._scope(await operation.checkpoint())
        try:
            await self.pdfs._io(self._validate_root)
            collection = await self.pdfs._io(self._collection, scope)
            if collection is not None:
                await operation.checkpoint()
                await self.pdfs._io(self._remove, collection, scope, row["id"])
        except HTTPException:
            raise
        except Exception:
            raise rejection(503, "vector_cleanup_pending", "Vector cleanup remains pending.") from None
        await operation.checkpoint()

    async def probe(self, operation, conversation_id, vector, *, limit=4, snapshot=None):
        """Internal dense lookup. The calling service must hold a session operation."""
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Invalid probe limit")
        _check_embeddings([vector], 1)
        owner = await operation.checkpoint()
        scope = self._scope(owner)
        selections = SelectionRepository(self.pdfs.repository, self.clock)
        actual = await selections.snapshot(owner, conversation_id)
        if not actual or any(row.status != "ready" for row in actual):
            raise not_found()
        if snapshot is not None and snapshot != actual:
            raise IndexUnavailable()
        ids = tuple(row.id for row in actual)
        with self.pdfs.claim_many(ids):
            if actual != await selections.snapshot(await operation.checkpoint(), conversation_id):
                raise IndexUnavailable()
            collection = await self.pdfs._io(self._collection, scope)
            if collection is None:
                raise IndexMissing()
            for row in actual:
                await operation.checkpoint()
                if row.index_version != FINGERPRINT:
                    raise IndexUnavailable()
                await self.pdfs._io(self._verify, collection, scope, row.id,
                                    row.chunk_count, row.page_count)
            await operation.checkpoint()
            result = await self.pdfs._io(collection.query, query_embeddings=[vector], n_results=limit,
                where={"$and": [{"document_id": {"$in": list(ids)}}, {"owner_namespace": scope},
                                {"index_version": FINGERPRINT}]},
                include=["metadatas", "documents", "distances"])
            if actual != await selections.snapshot(await operation.checkpoint(), conversation_id):
                raise IndexUnavailable()
            for metadata in result["metadatas"][0]:
                if metadata["owner_namespace"] != scope or metadata["document_id"] not in ids:
                    raise IndexUnavailable()
            return result

    def rank(self, owner, snapshot, result, *, limit):
        """Independently validate returned hits against SQLite and the owner namespace."""
        from app.services.rag_service import Evidence

        documents = {row.id: (row, _identifiers(row.id, row.chunk_count)) for row in snapshot}
        scope = self._scope(owner)
        fields = ("ids", "documents", "metadatas", "distances")
        try:
            if any(len(result[field]) != 1 for field in fields):
                raise IndexUnavailable()
            hits = list(zip(*(result[field][0] for field in fields), strict=True))
            if len(hits) > limit or len({hit[0] for hit in hits}) != len(hits):
                raise IndexUnavailable()
            evidence = []
            previous_distance = -1.0
            for rank, (identifier, text, meta, distance) in enumerate(hits, start=1):
                row, ids = documents[meta["document_id"]]
                chunk, page = meta["chunk"], meta["page"]
                if (set(meta) != {"owner_namespace", "index_version", "document_id", "chunk", "page"}
                        or meta["owner_namespace"] != scope or meta["index_version"] != FINGERPRINT
                        or type(chunk) is not int or not 0 <= chunk < len(ids) or ids[chunk] != identifier
                        or type(page) is not int or not 0 <= page < row.page_count
                        or not isinstance(text, str) or not text.strip() or len(text) > CONFIG["chunk_size"]
                        or type(distance) not in {int, float} or not math.isfinite(distance)
                        or distance < 0 or distance < previous_distance):
                    raise IndexUnavailable()
                previous_distance = distance
                evidence.append(Evidence(f"S{rank}", identifier, row.id, row.filename, page + 1,
                                         text, rank, float(distance)))
            return evidence
        except (KeyError, IndexError, ValueError, TypeError, OverflowError):
            raise IndexUnavailable() from None
