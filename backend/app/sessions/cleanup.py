"""Adapters for terminal-session storage and bounded startup reconciliation."""

from itertools import islice
import os
import sys

from app.ownership import OwnerType, ResourceKind, _storage_namespace
from app.sessions.lifecycle import CleanupTarget, ResourceStore
from app.sessions.pdf_storage import OWNER_ID
from app.sessions.repository import timestamp
from app.sessions.vector_index import SessionVectorIndex
from app.utils.logging import get_logger

logger = get_logger(__name__)
STARTUP_BATCH = 100
AUDIT_BATCH = 256


def _terminal_id(target):
    if (type(target) is not CleanupTarget or target.owner_type is not OwnerType.SESSION
            or not OWNER_ID.fullmatch(target.owner_id)):
        raise ValueError("A terminal session cleanup target is required")
    return target.owner_id


class PDFCleanup:
    store = ResourceStore.PDF

    def __init__(self, pdfs):
        self.pdfs = pdfs

    async def cleanup(self, target):
        await self.pdfs._io(self.pdfs._cleanup_owner, _terminal_id(target), delete=True)

    async def verify_absent(self, target):
        return await self.pdfs._io(self.pdfs._cleanup_owner, _terminal_id(target))


class VectorCleanup:
    store = ResourceStore.VECTOR

    def __init__(self, pdfs, index):
        self.pdfs = pdfs
        self.index = index
        self.root = pdfs.repository.path.parent / "vectors"

    def _storage(self, inspect):
        if self.index is not None:
            return inspect(self.index)
        # Resource feature gates only control access. Existing private storage
        # still needs verification when indexing is disabled.
        try:
            self.root.lstat()
        except FileNotFoundError:
            return inspect(None)
        if sys.platform != "linux":
            raise RuntimeError("Existing anonymous vectors require private Linux storage")
        index = SessionVectorIndex(self.pdfs, self.pdfs.settings, cleanup_only=True)
        index.initialize()
        try:
            return inspect(index)
        finally:
            index._client.close()

    def _purge(self, owner_id, *, delete=False):
        scope = _storage_namespace(OwnerType.SESSION, owner_id, ResourceKind.DOCUMENT)
        return self._storage(lambda index: index is None or index._cleanup_collection(scope, delete=delete))

    async def cleanup(self, target):
        await self.pdfs._io(self._purge, _terminal_id(target), delete=True)

    async def verify_absent(self, target):
        return await self.pdfs._io(self._purge, _terminal_id(target))


async def reconcile_startup(pdfs, vectors):
    """Inspect bounded work before serving traffic in the single-process deployment."""
    repository = pdfs.repository

    def inventory(db):
        owners = [row[0] for row in db.execute("SELECT owner_id FROM anonymous_sessions ORDER BY owner_id LIMIT 4097")]
        rows = db.execute("""SELECT d.* FROM temporary_documents d JOIN anonymous_sessions s USING(owner_id)
            WHERE s.expired_at IS NULL AND s.revoked_at IS NULL AND s.expires_at>?
            AND (d.status IN ('uploading','deleting','ready') OR
                 (d.status='processing' AND d.index_version IS NOT NULL))
            ORDER BY CASE d.status WHEN 'uploading' THEN 0 WHEN 'deleting' THEN 1
                WHEN 'processing' THEN 2 ELSE 3 END, d.id LIMIT ?""",
            (timestamp(pdfs.clock), STARTUP_BATCH + 1)).fetchall()
        return owners, [dict(row) for row in rows]

    owners, rows = await repository._transaction(inventory)
    known = [owner for owner in owners if OWNER_ID.fullmatch(owner)]
    directories = {pdfs.owner_directory_name(owner) for owner in known}
    scopes = {_storage_namespace(OwnerType.SESSION, owner, ResourceKind.DOCUMENT) for owner in known}

    def audit():
        count = 0
        limited = len(owners) > 4096
        if sys.platform == "linux":
            pdfs._validate_root()
            try:
                with pdfs._root_fd() as fd, os.scandir(fd) as entries:
                    sample = list(islice(entries, AUDIT_BATCH + 1))
                    count += sum(entry.name not in directories or not entry.is_dir(follow_symlinks=False)
                                 for entry in sample[:AUDIT_BATCH])
                    limited |= len(sample) > AUDIT_BATCH
            except FileNotFoundError:
                pass
        names = vectors._storage(lambda index: [] if index is None else
                                 index._client.list_collections(limit=AUDIT_BATCH + 1))
        count += sum(collection.name not in scopes for collection in names[:AUDIT_BATCH])
        return count, limited or len(names) > AUDIT_BATCH

    try:
        unknown, limited = await pdfs._io(audit)
    except Exception:
        logger.warning("Anonymous orphan inventory unavailable; storage left untouched")
    else:
        if unknown or limited:
            logger.warning("Anonymous orphan inventory requires review (unmatched={}, limited={})", unknown, limited)

    def recover(row):
        prior = row["status"]
        if prior == "ready":
            pdfs._reference(row)
            try:
                with pdfs.open_final(row):
                    return None
            except FileNotFoundError:
                return "deleting", "cleanup"
        if prior in ("uploading", "deleting"):
            # A configured but unavailable PDF root is not absence.
            pdfs._remove(row)
        if row["index_version"] is not None:
            scope = _storage_namespace(OwnerType.SESSION, row["owner_id"], ResourceKind.DOCUMENT)

            def remove_index(index):
                if index is not None:
                    collection = index._collection(scope)
                    if collection is not None:
                        index._remove(collection, scope, row["id"])

            vectors._storage(remove_index)
        if prior == "deleting":
            return "deleting", None
        return "error", "upload" if prior == "uploading" else "index"

    failures = 0
    for row in rows[:STARTUP_BATCH]:
        try:
            update = await pdfs._io(recover, row)
        except Exception:
            failures += 1
            continue
        if update is None:
            continue

        def acknowledge(db):
            status, failure = update
            # Missing READY files become a durable deleting tombstone. Keep
            # their vector generation until a later deletion verifies absence.
            keep_generation = row["status"] in {"ready", "processing"}
            changed = db.execute("""UPDATE temporary_documents SET status=?,failure=?,
                index_version=?,updated_at=MAX(updated_at+1,?)
                WHERE owner_id=? AND id=? AND status=? AND updated_at=?""",
                (status, failure, row["index_version"] if keep_generation else None,
                 timestamp(pdfs.clock), row["owner_id"], row["id"], row["status"], row["updated_at"]))
            if changed.rowcount and status == "deleting":
                db.execute("DELETE FROM temporary_selections WHERE owner_id=? AND document_id=?",
                           (row["owner_id"], row["id"]))
        await repository._transaction(acknowledge)
    if failures or len(rows) > STARTUP_BATCH:
        logger.warning("Anonymous startup recovery retained unresolved work (failures={}, limited={})",
                       failures, len(rows) > STARTUP_BATCH)
