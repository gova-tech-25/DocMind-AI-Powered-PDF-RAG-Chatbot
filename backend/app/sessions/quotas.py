"""Durable per-document charges. Mutations run inside an owner's SQLite write fence."""

from typing import NamedTuple

from fastapi import HTTPException

from app.core.resource_admission import ResourceOverload


_MESSAGES = {
    "document": "The session has reached its document limit.",
    "pdf_bytes": "The session has reached its total PDF storage limit.",
    "text": "The session has reached its total extracted text limit.",
    "chunk": "The session has reached its total searchable chunk limit.",
    "vector": "The session has reached its total indexed vector limit.",
}


class QuotaExceeded(HTTPException):
    def __init__(self, resource):
        super().__init__(409, {"code": f"session_{resource}_quota", "message": _MESSAGES[resource]})


def quota_error(resource):
    if resource.startswith("global_"):
        return ResourceOverload(f"{resource}_capacity", "Shared resource capacity is full. Try again shortly.")
    return QuotaExceeded(resource)


class IndexBudget(NamedTuple):
    characters: int
    units: int
    unit_limit: str


def _usage(db, owner_id, *, exclude=""):
    # Chunks and vectors both charge one unit per chunk in the current index.
    scope = " AND owner_id=?" if owner_id is not None else ""
    args = (exclude, owner_id) if scope else (exclude,)
    return db.execute("""SELECT COUNT(*), COALESCE(SUM(pdf_bytes_charge),0),
        COUNT(*)-COUNT(pdf_bytes_charge), COALESCE(SUM(text_charge),0),
        COALESCE(SUM(index_units_charge),0)
        FROM temporary_documents WHERE quota_document=1 AND id!=?""" + scope, args).fetchone()


def reserve_upload(db, owner_id, settings, requested, minimum):
    """Return the bytes this draft may copy. Unknown sizes reserve available space."""
    documents, used, unknown, _, _ = _usage(db, owner_id)
    if documents >= settings.anonymous_session_max_documents:
        raise QuotaExceeded("document")
    available = settings.anonymous_session_max_pdf_bytes - used
    file_limit = settings.max_file_size_mb * 1024**2
    if unknown or available < minimum or (requested is not None and requested > available):
        raise QuotaExceeded("pdf_bytes")
    all_documents, all_bytes, unknown, _, _ = _usage(db, None)
    if all_documents >= settings.global_max_documents:
        raise quota_error("global_document")
    global_available = settings.global_max_pdf_bytes - all_bytes
    if unknown or global_available < minimum or (requested is not None and requested > global_available):
        raise quota_error("global_pdf_bytes")
    reserved = max(minimum, requested) if requested is not None else min(available, global_available, file_limit)
    reason = "global_pdf_bytes" if global_available < available else "pdf_bytes"
    return reserved, reason


def index_budget(db, owner_id, identifier, settings, *, max_characters, max_chunks):
    """Exclude this document's old index when reserving its replacement."""
    _, _, _, used_text, used_units = _usage(db, owner_id, exclude=identifier)
    characters = min(settings.anonymous_session_max_text_characters - used_text, max_characters)
    chunks = settings.anonymous_session_max_chunks - used_units
    vectors = settings.anonymous_session_max_vectors - used_units
    if characters <= 0:
        raise QuotaExceeded("text")
    _, _, _, _, global_units = _usage(db, None, exclude=identifier)
    capacity, reason = min(
        (chunks, "chunk"), (vectors, "vector"),
        (settings.global_max_chunks - global_units, "global_chunk"),
        (settings.global_max_vectors - global_units, "global_vector"),
        key=lambda limit: limit[0],
    )
    if capacity <= 0:
        raise quota_error(reason)
    return IndexBudget(characters, min(max_chunks, capacity), reason)
