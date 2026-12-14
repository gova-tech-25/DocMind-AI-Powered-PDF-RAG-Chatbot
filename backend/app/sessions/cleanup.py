"""Adapters for terminal-session storage and bounded startup reconciliation."""

from itertools import islice
import os
import sys

from fastapi import HTTPException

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


_PDF_CHARGED = "(pdf_bytes_charge IS NULL OR pdf_bytes_charge>0)"
_VECTOR_CHARGED = "index_units_charge>0"


async def _unavailable_charged_store(pdfs, root, condition, *, owner_id=None):
    # These predicates are internal constants. A missing storage root cannot
    # confirm absence for an owner with outstanding charges.
    def exists():
        try:
            root.lstat()
        except FileNotFoundError:
            return False
        return True

    if await pdfs._io(exists):
        return False
    scope = " AND owner_id=?" if owner_id is not None else ""
    parameters = (owner_id,) if owner_id is not None else ()
    return await pdfs.repository._transaction(lambda db: db.execute(
        "SELECT 1 FROM temporary_documents WHERE quota_document=1 AND "
        + condition + scope + " LIMIT 1", parameters,
    ).fetchone() is not None)


async def check_resource_roots(pdfs, *, pdf_enabled, vector_enabled):
    if pdf_enabled and await _unavailable_charged_store(pdfs, pdfs.root, _PDF_CHARGED):
        raise RuntimeError("Existing anonymous PDF storage is unavailable.")
    if vector_enabled and await _unavailable_charged_store(pdfs, pdfs.repository.vector_directory, _VECTOR_CHARGED):
        raise RuntimeError("Existing anonymous vector storage is unavailable.")


class PDFCleanup:
    store = ResourceStore.PDF

    def __init__(self, pdfs):
        self.pdfs = pdfs

    async def cleanup(self, target):
        await self.pdfs._io(self.pdfs._cleanup_owner, _terminal_id(target), delete=True)

    async def verify_absent(self, target):
        owner_id = _terminal_id(target)
        if await _unavailable_charged_store(
            self.pdfs, self.pdfs.root, _PDF_CHARGED, owner_id=owner_id,
        ):
            return False
        return await self.pdfs._io(self.pdfs._cleanup_owner, owner_id)


class VectorCleanup:
    store = ResourceStore.VECTOR

    def __init__(self, pdfs, index):
        self.pdfs = pdfs
        self.index = index
        self.root = pdfs.repository.vector_directory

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
        owner_id = _terminal_id(target)
        if await _unavailable_charged_store(self.pdfs, self.root, _VECTOR_CHARGED, owner_id=owner_id):
            return False
        return await self.pdfs._io(self._purge, owner_id)


async def _audit_roots(pdfs, vectors):
    owners = await pdfs.repository._transaction(lambda db: [row[0] for row in db.execute(
        "SELECT owner_id FROM anonymous_sessions ORDER BY owner_id LIMIT 4097",
    )])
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

class DocumentRecovery:
    """Bounded, resumable scans of durable document obligations.

    The existing lifecycle runs this after terminal work. Startup checks a
    page before serving, then continues the sweep without starving later IDs.
    """

    _predicate = """s.expired_at IS NULL AND s.revoked_at IS NULL AND s.expires_at>?
        AND (d.status='uploading' OR (d.status='deleting' AND d.quota_document=1)
             OR (d.status='processing' AND d.index_version IS NOT NULL)
             OR (d.status='error' AND d.index_version IS NOT NULL
                 AND (d.text_charge>0 OR d.index_units_charge>0))
             OR (? AND d.status='ready'))"""

    def __init__(self, pdfs, vectors):
        self.pdfs, self.vectors = pdfs, vectors
        self.repository = pdfs.repository
        self.cursor = ""
        self.check_ready = True

    def _inventory(self, db, suffix, args):
        return db.execute("""SELECT d.* FROM temporary_documents d
            JOIN anonymous_sessions s USING(owner_id) WHERE """ + self._predicate + suffix,
            (timestamp(self.pdfs.clock), self.check_ready, *args),
        )

    async def step(self, *, limit=None):
        limit = STARTUP_BATCH if limit is None else limit
        rows = await self.repository._transaction(lambda db: [
            dict(row) for row in self._inventory(db, " AND d.id>? ORDER BY d.id LIMIT ?", (self.cursor, limit + 1))
        ])
        completed = deferred = unresolved = 0
        for candidate in rows[:limit]:
            self.cursor = candidate["id"]
            try:
                with self.pdfs.claim(candidate["id"]):
                    # The request may have completed after this batch was read.
                    current = await self.repository._transaction(lambda db: self._inventory(
                        db, " AND d.owner_id=? AND d.id=? AND d.status=? AND d.updated_at=?",
                        (candidate["owner_id"], candidate["id"], candidate["status"], candidate["updated_at"]),
                    ).fetchone())
                    if current is None:
                        continue
                    row = dict(current)
                    update = await self.pdfs._io(self._recover, row)
                    if update is not None:
                        await self.repository._transaction(lambda db: self._acknowledge(db, row, *update))
                        completed += 1
            except HTTPException as exc:
                if exc.status_code != 409:
                    unresolved += 1
                else:
                    deferred += 1
            except Exception:
                unresolved += 1
        more = len(rows) > limit
        if not more:
            self.cursor = ""
            self.check_ready = False
        if unresolved:
            logger.warning("Anonymous document recovery retained unresolved work (count={})", unresolved)
        if more:
            logger.info("Anonymous document recovery will continue on the next sweep")
        return {"completed": completed, "deferred": deferred, "unresolved": unresolved, "more": more}

    def _recover(self, row):
        pdfs, vectors = self.pdfs, self.vectors
        prior = row["status"]
        if prior == "ready":
            try:
                with pdfs.open_final(row):
                    return None
            except FileNotFoundError:
                return "deleting", "cleanup"
            except OSError:
                # An ambiguous PDF cannot keep an eligible index. Preserve the
                # file and its charge for explicit removal or reprocessing.
                return "error", "cleanup"
        if prior in {"uploading", "deleting"}:
            pdfs._remove(row)
        if row["index_version"] is not None:
            if row["index_units_charge"] > 0:
                vectors.root.lstat()  # An unavailable charged root is not proof of absence.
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

    def _acknowledge(self, db, row, status, failure):
        prior = row["status"]
        keep_generation = prior in {"ready", "processing"}
        pdf_removed = prior in {"uploading", "deleting"}
        vectors_removed = prior != "ready"
        changed = db.execute("""UPDATE temporary_documents SET status=?,failure=?,
            index_version=?,updated_at=MAX(updated_at+1,?),
            quota_document=CASE WHEN ? THEN 0 ELSE quota_document END,
            pdf_bytes_charge=CASE WHEN ? THEN 0 ELSE pdf_bytes_charge END,
            text_charge=CASE WHEN ? THEN 0 ELSE text_charge END,
            index_units_charge=CASE WHEN ? THEN 0 ELSE index_units_charge END
            WHERE owner_id=? AND id=? AND status=? AND updated_at=?""",
            (status, failure, row["index_version"] if keep_generation else None, timestamp(self.pdfs.clock),
             pdf_removed, pdf_removed, vectors_removed, vectors_removed,
             row["owner_id"], row["id"], prior, row["updated_at"]))
        if changed.rowcount and status == "deleting":
            db.execute("DELETE FROM temporary_selections WHERE owner_id=? AND document_id=?",
                       (row["owner_id"], row["id"]))


async def reconcile_startup(pdfs, vectors):
    await _audit_roots(pdfs, vectors)
    recovery = DocumentRecovery(pdfs, vectors)
    # Keep the startup pass small. The same cursor is continued by the monitor.
    await recovery.step()
    return recovery
