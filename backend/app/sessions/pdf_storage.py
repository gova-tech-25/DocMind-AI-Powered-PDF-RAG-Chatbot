"""Private, single-process PDF storage for the opt-in anonymous document API."""

import hashlib
import os
from contextlib import contextmanager, closing
from pathlib import Path
import re
import stat
import sys

from anyio import CancelScope, Lock, WouldBlock

from app.core.admission import rejection
from app.core.exceptions import DocumentFailure
from app.core.filenames import safe_filename
from app.ownership import not_found
from app.sessions.repository import SessionStoreUnavailable, timestamp
from app.sessions.resources import DocumentRepository


CHUNK = 256 * 1024
DOCUMENT_ID = re.compile(r"doc_[0-9a-f]{32}")
OWNER_ID = re.compile(r"anon_[0-9a-f]{32}")
OWNER_FILE = re.compile(r"(doc_[0-9a-f]{32})\.(pdf|part)")


class SessionPDFStorage:
    def __init__(self, settings, repository, service):
        self.settings = settings
        self.repository = repository
        self.clock = lambda: service.clock()
        self.documents = DocumentRepository(repository, self.clock)
        self.root = Path(settings.anonymous_pdf_root or repository.pdf_directory)
        self.locks = tuple(Lock() for _ in range(256))

    async def _io(self, function, *args, **kwargs):
        # Reuse the repository's non-abandoning worker join so cancellation does
        # not release an operation slot while a filesystem call is still writing.
        with CancelScope(shield=True):
            return await self.repository._thread(lambda: function(*args, **kwargs))

    @staticmethod
    def _directory_flags():
        return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    @contextmanager
    def _root_fd(self, *, create=False):
        fd = os.open("/", self._directory_flags())
        try:
            for i, component in enumerate(self.root.parts[1:], 2):
                if create and i == len(self.root.parts):
                    try:
                        os.mkdir(component, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(component, self._directory_flags(), dir_fd=fd)
                os.close(fd)
                fd = child
            if not self._private_directory(fd):
                raise PermissionError("Private PDF storage required")
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _private_directory(fd):
        info = os.fstat(fd)
        return info.st_uid == os.geteuid() and not info.st_mode & 0o077

    def _validate_root(self):
        account = Path(self.settings.upload_dir).resolve()
        account_vectors = Path(self.settings.chroma_persist_dir).resolve()
        source = Path(__file__).resolve()
        repo = next((parent for parent in source.parents if (parent / ".git").exists()),
                    source.parents[1])
        if (sys.platform != "linux" or not self.root.is_absolute() or len(self.root.parts) < 2
                or ".." in self.root.parts or any("onedrive" in p.lower() for p in self.root.parts)
                or self.root.is_relative_to(repo) or self.root.is_relative_to(account)
                or account.is_relative_to(self.root) or self.repository.path.is_relative_to(self.root)
                or self.root.is_relative_to(account_vectors) or account_vectors.is_relative_to(self.root)):
            raise RuntimeError("Use private local Linux PDF storage outside account and source paths")

    async def initialize(self, *, recover=True):
        self._validate_root()
        try:
            await self._io(self._initialize_root)
        except OSError:
            raise RuntimeError("Anonymous PDF storage unavailable") from None
        if recover:
            await self.recover_interrupted()

    def _initialize_root(self):
        with self._root_fd(create=True):
            pass

    async def check_readiness(self) -> None:
        def probe():
            with self._root_fd() as fd:
                if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True):
                    raise PermissionError("Private PDF storage is inaccessible")

        self._validate_root()
        await self._io(probe)

    @contextmanager
    def _owner_fd(self, owner_id, *, create=False):
        directory = self.owner_directory_name(owner_id)
        with self._root_fd() as root:
            if create:
                try:
                    os.mkdir(directory, 0o700, dir_fd=root)
                    os.fsync(root)
                except FileExistsError:
                    pass
            fd = os.open(directory, self._directory_flags(), dir_fd=root)
            try:
                if not self._private_directory(fd):
                    raise PermissionError("Private owner storage required")
                yield fd
            finally:
                os.close(fd)

    @staticmethod
    def owner_directory_name(owner_id):
        if not OWNER_ID.fullmatch(owner_id):
            raise ValueError("Invalid internal session identity")
        return hashlib.sha256(("docmind-pdf:" + owner_id).encode()).hexdigest()

    @staticmethod
    def _reference(row):
        ref = row["storage_ref"]
        if not DOCUMENT_ID.fullmatch(ref) or ref != row["id"]:
            raise FileNotFoundError("Unresolved document reference")
        return ref

    def _chunk(self, row, suffix, data, *, start=False):
        ref = self._reference(row)
        with self._owner_fd(row["owner_id"], create=start) as directory:
            name = ref + suffix
            flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            flags |= os.O_CREAT | os.O_EXCL if start else os.O_APPEND
            fd = os.open(name, flags, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as file:
                    info = os.fstat(file.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise OSError("Invalid staging inode")
                    file.write(data)
            except OSError:
                if start:
                    try:
                        os.unlink(name, dir_fd=directory)
                    except OSError:
                        pass  # Startup reconciliation can still locate the draft.
                raise

    def _publish(self, row):
        ref = self._reference(row)
        with self._owner_fd(row["owner_id"]) as directory:
            with closing(self._open_file(directory, ref + ".part")) as file:
                os.fsync(file.fileno())
            os.link(ref + ".part", ref + ".pdf", src_dir_fd=directory,
                    dst_dir_fd=directory, follow_symlinks=False)
            os.unlink(ref + ".part", dir_fd=directory)
            os.fsync(directory)

    @staticmethod
    def _open_file(directory, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        file = os.fdopen(fd, "rb")
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            file.close()
            raise OSError("Invalid PDF inode")
        return file

    @contextmanager
    def open_final(self, row):
        ref = self._reference(row)
        with self._owner_fd(row["owner_id"]) as directory:
            with closing(self._open_file(directory, ref + ".pdf")) as file:
                if os.fstat(file.fileno()).st_size != row["file_size"]:
                    raise OSError("Inconsistent PDF size")
                yield file

    def _read(self, row, offset, count):
        with self.open_final(row) as file:
            file.seek(offset)
            return file.read(count)

    def _remove(self, row, suffixes=(".part", ".pdf")):
        ref = self._reference(row)
        with self._root_fd():
            # A missing owner directory is absence only when the root is available.
            try:
                with self._owner_fd(row["owner_id"]) as directory:
                    for suffix in suffixes:
                        try:
                            os.unlink(ref + suffix, dir_fd=directory)
                        except FileNotFoundError:
                            pass
                        try:
                            os.stat(ref + suffix, dir_fd=directory, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        raise OSError("PDF cleanup remains unresolved")
                    os.fsync(directory)
            except FileNotFoundError:
                pass

    def _cleanup_owner(self, owner_id, *, delete=False):
        """Inspect a trusted terminal owner's directory without following links."""
        from itertools import islice

        name = self.owner_directory_name(owner_id)
        if sys.platform != "linux":
            # Anonymous PDF storage was never supported here. Existing storage
            # is an unresolved obligation, not authorization to delete it.
            try:
                self.root.lstat()
            except FileNotFoundError:
                return True
            return False
        self._validate_root()
        try:
            with self._root_fd() as root:
                try:
                    fd = os.open(name, self._directory_flags(), dir_fd=root)
                except FileNotFoundError:
                    return True
                try:
                    if not self._private_directory(fd):
                        raise PermissionError("Private owner storage required")
                    if not delete:
                        return False
                    with os.scandir(fd) as entries:
                        batch = [entry.name for entry in islice(entries, 128)]
                    for entry in batch:
                        match = OWNER_FILE.fullmatch(entry)
                        if not match:
                            continue
                        info = os.stat(entry, dir_fd=fd, follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                            continue
                        if info.st_nlink == 2:
                            # Interrupted publication can leave our two names
                            # for the same inode. No other hard link is accepted.
                            other = match[1] + (".part" if match[2] == "pdf" else ".pdf")
                            try:
                                sibling = os.stat(other, dir_fd=fd, follow_symlinks=False)
                            except FileNotFoundError:
                                continue
                            if (sibling.st_dev, sibling.st_ino) != (info.st_dev, info.st_ino):
                                continue
                        elif info.st_nlink != 1:
                            continue
                        os.unlink(entry, dir_fd=fd)
                    os.fsync(fd)
                    with os.scandir(fd) as entries:
                        if next(entries, None) is not None:
                            return False
                finally:
                    os.close(fd)
                os.rmdir(name, dir_fd=root)
                os.fsync(root)
                return True
        except FileNotFoundError:
            # Only an absent root is confirmed here. Failures inside a
            # previously opened directory must be retried by the journal.
            try:
                with self._root_fd():
                    pass
            except FileNotFoundError:
                return True
            raise

    @contextmanager
    def claim(self, identifier):
        with self.claim_many([identifier]):
            yield

    @contextmanager
    def claim_many(self, identifiers):
        stripes = set()
        for identifier in identifiers:
            if not DOCUMENT_ID.fullmatch(identifier):
                raise not_found()
            stripes.add(hashlib.sha256(identifier.encode()).digest()[0])
        acquired = []
        try:
            for stripe in sorted(stripes):
                lock = self.locks[stripe]
                lock.acquire_nowait()
                acquired.append(lock)
            yield
        except WouldBlock:
            raise rejection(409, "document_busy", "Document operation in progress.") from None
        finally:
            for lock in reversed(acquired):
                lock.release()

    async def save(self, operation, upload):
        try:
            name = safe_filename(upload.filename)
        except DocumentFailure:
            raise rejection(400, "invalid_filename", "Invalid display filename.") from None
        if Path(name).suffix.lower() != ".pdf" or ".pdf" not in self.settings.allowed_extensions:
            raise rejection(415, "invalid_extension", "Only PDF uploads are accepted.")
        limit = self.settings.max_file_size_mb * 1024 * 1024
        if upload.size is not None and upload.size > limit:
            raise rejection(413, "file_too_large", "The PDF exceeds the file size limit.")
        head = await upload.read(5)
        if head != b"%PDF-":
            raise rejection(400, "invalid_pdf", "Expected a nonempty PDF with a PDF signature.")
        owner = await operation.checkpoint()
        row = await self.documents.create(owner, filename=name, file_size=0)
        with self.claim(row["id"]):
            created = False
            published = False
            complete = False

            def start_copy():
                nonlocal created
                self._chunk(row, ".part", head, start=True)
                created = True  # Capture success even if the awaiting task was cancelled.

            try:
                await operation.checkpoint()
                await self._io(start_copy)
                size = len(head)
                while chunk := await upload.read(min(CHUNK, limit - size + 1)):
                    size += len(chunk)
                    if size > limit:
                        raise rejection(413, "file_too_large", "The PDF exceeds the file size limit.")
                    await operation.checkpoint()
                    await self._io(self._chunk, row, ".part", chunk)
                await operation.checkpoint()
                await self._io(self._publish, row)
                published = True

                def store(db, key):
                    updated = db.execute("""UPDATE temporary_documents
                        SET status='processing',file_size=?,updated_at=MAX(updated_at,?)
                        WHERE owner_id=? AND id=? AND status='uploading' RETURNING *""",
                        (size, timestamp(self.clock), key, row["id"])).fetchone()
                    if updated is None:
                        raise not_found()
                    return dict(updated)

                result = await operation.sqlite_write(store)
                complete = True
                return result
            except (OSError, SessionStoreUnavailable):
                raise rejection(503, "pdf_storage_unavailable", "PDF storage is temporarily unavailable.") from None
            finally:
                if not complete:
                    with CancelScope(shield=True):
                        # If publication or SQLite commit outcome is uncertain, the
                        # durable uploading row or stored row is the recovery record.
                        try:
                            if created and not published:
                                await self._io(self._remove, row, (".part",))
                        except OSError:
                            pass

    async def recover_interrupted(self):
        """At startup, discard incomplete uploads in one bounded batch."""
        def candidates(db):
            return [dict(row) for row in db.execute("""SELECT * FROM temporary_documents
                WHERE status='uploading' ORDER BY id LIMIT 100""")]

        for row in await self.repository._transaction(candidates):
            try:
                await self._io(self._remove, row)
            except OSError:
                continue
            await self.repository._transaction(lambda db: db.execute("""UPDATE temporary_documents
                SET status='error',failure='upload',updated_at=MAX(updated_at,?)
                WHERE owner_id=? AND id=? AND status='uploading'""",
                (timestamp(self.clock), row["owner_id"], row["id"])))

    async def delete(self, operation, identifier, *, vector_cleanup=None):
        await self.documents.get(await operation.checkpoint(), identifier)
        with self.claim(identifier):
            owner = await operation.checkpoint()
            row = await self.documents.request_deletion(owner, identifier)
            try:
                await self._io(self._remove, row)
            except OSError:
                raise rejection(503, "pdf_cleanup_pending", "PDF cleanup remains pending.") from None
            if row["index_version"] is not None:
                if vector_cleanup is None:
                    raise rejection(503, "vector_cleanup_pending", "Vector cleanup remains pending.")
                await vector_cleanup(operation, row)
            # Keep the deleting tombstone for idempotent retries and future vector cleanup.

    async def chunk(self, operation, row, offset):
        await operation.checkpoint()
        try:
            data = await self._io(self._read, row, offset, CHUNK)
        except OSError:
            raise not_found() from None
        await operation.checkpoint()
        return data
