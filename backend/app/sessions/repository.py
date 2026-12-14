"""Bounded, off-thread SQLite operations. No raw bearer credential enters here."""

from __future__ import annotations

import asyncio
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from collections.abc import Callable

from app.sessions.models import AnonymousSession, CleanupState


class SessionStoreUnavailable(RuntimeError):
    def __init__(self):
        super().__init__("Anonymous session storage unavailable.")


class SessionCollision(RuntimeError):
    def __init__(self):
        super().__init__("Anonymous session identifier collision.")


class SessionCapacityReached(RuntimeError):
    def __init__(self):
        super().__init__("Anonymous session storage capacity reached.")


SQLITE_GROWTH_BYTES = 2 * 1024**2


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(clock: Callable[[], datetime]) -> int:
    value = clock()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Session clock must return a timezone-aware datetime.")
    delta = value.astimezone(timezone.utc) - EPOCH
    if delta < timedelta():
        raise ValueError("Session clock must be on or after the UTC epoch.")
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


SCHEMA = """
CREATE TABLE anonymous_sessions (
    owner_id TEXT PRIMARY KEY NOT NULL CHECK(length(owner_id) = 37),
    credential_digest BLOB UNIQUE NOT NULL CHECK(typeof(credential_digest) = 'blob' AND length(credential_digest) = 32),
    created_at INTEGER NOT NULL CHECK(created_at >= 0),
    last_activity_at INTEGER NOT NULL CHECK(last_activity_at >= created_at),
    expires_at INTEGER NOT NULL CHECK(expires_at > last_activity_at),
    expired_at INTEGER,
    revoked_at INTEGER,
    cleanup_state TEXT NOT NULL CHECK(cleanup_state IN ('not_ready', 'pending', 'complete')),
    cleanup_eligible_at INTEGER,
    CHECK(expired_at IS NULL OR expired_at = expires_at),
    CHECK((expired_at IS NULL AND revoked_at IS NULL AND cleanup_state = 'not_ready' AND cleanup_eligible_at IS NULL)
       OR ((expired_at IS NOT NULL OR revoked_at IS NOT NULL) AND cleanup_state IN ('pending', 'complete') AND cleanup_eligible_at IS NOT NULL))
)
"""


def _model(row: sqlite3.Row | None) -> AnonymousSession | None:
    if row is None:
        return None
    data = dict(row)
    for name in ("created_at", "last_activity_at", "expires_at", "expired_at", "revoked_at", "cleanup_eligible_at"):
        if data[name] is not None:
            data[name] = EPOCH + timedelta(microseconds=data[name])
    data["cleanup_state"] = CleanupState(data["cleanup_state"])
    return AnonymousSession(**data)


class SessionRepository:
    """One short transaction/connection per operation plus a WAL anchor.

    The async gate bounds in-process access; SQLite serializes other instances.
    Cancellation waits for an already-running operation before releasing the gate.
    A cancelled caller must regard an in-flight mutation's outcome as uncertain.
    """

    def __init__(self, path: Path, *, busy_timeout_ms: int = 250, disk=None):
        self.path = Path(path)
        if not self.path.is_absolute() or not 1 <= busy_timeout_ms <= 5000:
            raise ValueError("Use an absolute session database path and bounded busy timeout.")
        self.busy_timeout_ms = busy_timeout_ms
        self.disk = disk
        self._gate = asyncio.Lock()
        self._open = False
        self._anchor: sqlite3.Connection | None = None

    @property
    def pdf_directory(self) -> Path:
        """Default PDF directory in the private temporary store."""
        return self.path.parent / "pdfs"

    @property
    def vector_directory(self) -> Path:
        """Shared location for the anonymous index and its recovery cleanup."""
        return self.path.parent / "vectors"

    async def _thread(self, operation):
        task = asyncio.create_task(asyncio.to_thread(operation))
        cancelled = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                if cancelled is None:
                    cancelled = exc
            except Exception:
                break
        if cancelled is not None:
            # Retrieve an exception without exposing sensitive SQLite diagnostics.
            if not task.cancelled():
                task.exception()
            raise cancelled
        return task.result()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=self.busy_timeout_ms / 1000,
                                     isolation_level=None, check_same_thread=False)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise sqlite3.OperationalError("Foreign-key enforcement unavailable")
            connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            connection.execute("PRAGMA synchronous = FULL")
            return connection
        except BaseException:
            connection.close()
            raise

    async def initialize(self) -> None:
        async with self._gate:
            if self._open:
                return
            def initialize():
                try:
                    self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    if self.path.is_symlink() or self.path.parent.is_symlink():
                        raise OSError("Unsafe session storage link")
                    if os.name != "nt" and self.path.parent.stat().st_mode & 0o077:
                        raise OSError("Session directory must be private")
                    try:
                        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    except FileExistsError:
                        pass
                    else:
                        os.close(fd)
                    if os.name != "nt" and self.path.stat().st_mode & 0o077:
                        raise OSError("Session database must be private")
                    with closing(self._connect()) as db:
                        if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                            raise sqlite3.OperationalError("WAL unavailable")
                        db.execute("BEGIN IMMEDIATE")
                        try:
                            version = db.execute("PRAGMA user_version").fetchone()[0]
                            if version == 0:
                                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                                    raise sqlite3.DatabaseError("Unknown database schema")
                                db.execute(SCHEMA)
                                db.execute("CREATE INDEX session_expiration ON anonymous_sessions(expires_at, owner_id) WHERE expired_at IS NULL AND revoked_at IS NULL")
                                db.execute("CREATE INDEX session_cleanup ON anonymous_sessions(cleanup_eligible_at, owner_id) WHERE cleanup_state = 'pending'")
                                db.execute("PRAGMA user_version=1")
                                version = 1
                            if version == 1:
                                from app.sessions.journal import migrate
                                migrate(db)
                                db.execute("PRAGMA user_version=2")
                                version = 2
                            if version == 2:
                                from app.sessions.resource_schema import migrate_resources
                                migrate_resources(db)
                                db.execute("PRAGMA user_version=3")
                                version = 3
                            if version == 3:
                                db.execute("""ALTER TABLE temporary_messages ADD COLUMN query_state TEXT
                                    CHECK(query_state IS NULL OR (role='assistant' AND length(query_state)<=65536))""")
                                db.execute("PRAGMA user_version=4")
                                version = 4
                            if version == 4:
                                from app.sessions.resource_schema import migrate_quotas
                                migrate_quotas(db)
                                db.execute("PRAGMA user_version=5")
                            elif version != 5:
                                raise sqlite3.DatabaseError("Unsupported session schema")
                            for table in ("temporary_documents", "temporary_conversations",
                                          "temporary_messages", "temporary_selections"):
                                db.execute(f"SELECT owner_id FROM {table} LIMIT 0")
                            db.execute("""SELECT quota_document,pdf_bytes_charge,text_charge,index_units_charge
                                FROM temporary_documents LIMIT 0""")
                            if db.execute("PRAGMA foreign_key_check").fetchone():
                                raise sqlite3.DatabaseError("Invalid temporary ownership links")
                            db.execute("SELECT owner_id, credential_digest, created_at, last_activity_at, expires_at, expired_at, revoked_at, cleanup_state, cleanup_eligible_at FROM anonymous_sessions LIMIT 0")
                            db.execute("SELECT owner_id,state,eligible_at,attempts,next_attempt_at,failure,claim_token,lease_until,outcome FROM session_cleanup_jobs LIMIT 0")
                            db.commit()
                        except BaseException:
                            db.rollback()
                            raise
                    # Keep WAL membership stable between operations. Without this,
                    # last-connection checkpoint/deletion races with other openers.
                    self._anchor = self._connect()
                    self._anchor.execute("SELECT 1 FROM anonymous_sessions LIMIT 1").fetchone()
                except (sqlite3.Error, OSError):
                    if self._anchor is not None:
                        self._anchor.close()
                        self._anchor = None
                    raise SessionStoreUnavailable() from None
            try:
                await self._thread(initialize)
            except BaseException:
                await self._thread(self._close_anchor)
                raise
            self._open = True

    def _close_anchor(self):
        if self._anchor is not None:
            try:
                self._anchor.close()
            finally:
                self._anchor = None

    async def close(self) -> None:
        async with self._gate:
            self._open = False
            await self._thread(self._close_anchor)

    async def check_readiness(self) -> None:
        """Check the current SQLite file and schema without creating a database."""
        def probe():
            if self.path.is_symlink() or self.path.parent.is_symlink():
                raise SessionStoreUnavailable()
            with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=rw", uri=True,
                                         timeout=self.busy_timeout_ms / 1000)) as db:
                db.execute("SELECT owner_id FROM anonymous_sessions LIMIT 1").fetchone()

        if not self._open:
            raise SessionStoreUnavailable()
        await self._thread(probe)

    async def _transaction(self, operation, *, growing=False):
        async with self._gate:
            if not self._open:
                raise SessionStoreUnavailable()
            def run():
                try:
                    reservation = self.disk.reserve(self.path.parent, SQLITE_GROWTH_BYTES) if growing and self.disk else nullcontext()
                    with reservation, closing(self._connect()) as db:
                        db.execute("BEGIN IMMEDIATE")
                        try:
                            result = operation(db)
                            db.commit()
                            return result
                        except BaseException:
                            db.rollback()
                            raise
                except sqlite3.IntegrityError as exc:
                    if exc.sqlite_errorcode in {sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY, sqlite3.SQLITE_CONSTRAINT_UNIQUE}:
                        raise SessionCollision() from None
                    raise SessionStoreUnavailable() from None
                except (sqlite3.Error, OSError):
                    raise SessionStoreUnavailable() from None
            return await self._thread(run)

    @staticmethod
    def _expire(db, now: int, identifier, *, column: str = "credential_digest"):
        if column not in {"credential_digest", "owner_id"}:
            raise ValueError("Invalid internal session lookup.")
        db.execute(f"""UPDATE anonymous_sessions SET expired_at=expires_at,
                   cleanup_state='pending', cleanup_eligible_at=expires_at
                   WHERE {column}=? AND expires_at<=? AND expired_at IS NULL AND revoked_at IS NULL""", (identifier, now))

    async def create(self, owner_id: str, digest: bytes, clock, timeout_seconds: int,
                     *, max_records: int | None = None, max_active: int | None = None) -> AnonymousSession:
        def create(db):
            if max_records is not None and db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] >= max_records:
                raise SessionCapacityReached()
            now = timestamp(clock)
            if max_active is not None and db.execute("""SELECT 1 FROM anonymous_sessions
                WHERE expires_at>? AND expired_at IS NULL AND revoked_at IS NULL
                LIMIT 1 OFFSET ?""", (now, max_active - 1)).fetchone():
                raise SessionCapacityReached()
            db.execute("""INSERT INTO anonymous_sessions
                       (owner_id, credential_digest, created_at, last_activity_at, expires_at, cleanup_state)
                       VALUES (?, ?, ?, ?, ?, 'not_ready')""",
                       (owner_id, digest, now, now, now + timeout_seconds * 1_000_000))
            return _model(db.execute("SELECT * FROM anonymous_sessions WHERE owner_id=?", (owner_id,)).fetchone())
        return await self._transaction(create, growing=True)

    async def lookup(self, digest: bytes, clock) -> AnonymousSession | None:
        def lookup(db):
            self._expire(db, timestamp(clock), digest)
            return _model(db.execute("SELECT * FROM anonymous_sessions WHERE credential_digest=?", (digest,)).fetchone())
        return await self._transaction(lookup)

    async def lookup_owner(self, owner_id: str, clock) -> AnonymousSession | None:
        """Internal revalidation only; never an HTTP identity lookup endpoint."""
        def lookup(db):
            self._expire(db, timestamp(clock), owner_id, column="owner_id")
            return _model(db.execute("SELECT * FROM anonymous_sessions WHERE owner_id=?", (owner_id,)).fetchone())
        return await self._transaction(lookup)

    async def renew(self, digest: bytes, clock, timeout_seconds: int) -> AnonymousSession | None:
        def renew(db):
            now = timestamp(clock)  # Sample after acquiring the SQLite write lock.
            self._expire(db, now, digest)
            cursor = db.execute("""UPDATE anonymous_sessions
                                SET last_activity_at=MAX(last_activity_at, ?), expires_at=MAX(expires_at, ?)
                                WHERE credential_digest=? AND expired_at IS NULL AND revoked_at IS NULL
                                AND expires_at>? AND cleanup_state='not_ready'""",
                                (now, now + timeout_seconds * 1_000_000, digest, now))
            if cursor.rowcount == 0:
                return None
            return _model(db.execute("SELECT * FROM anonymous_sessions WHERE credential_digest=?", (digest,)).fetchone())
        return await self._transaction(renew)

    async def revoke(self, digest: bytes, clock) -> AnonymousSession | None:
        def revoke(db):
            now = timestamp(clock)
            self._expire(db, now, digest)
            db.execute("""UPDATE anonymous_sessions SET revoked_at=COALESCE(revoked_at, ?),
                       cleanup_state=CASE WHEN cleanup_state='complete' THEN 'complete' ELSE 'pending' END,
                       cleanup_eligible_at=COALESCE(cleanup_eligible_at, ?)
                       WHERE credential_digest=?""", (now, now, digest))
            return _model(db.execute("SELECT * FROM anonymous_sessions WHERE credential_digest=?", (digest,)).fetchone())
        return await self._transaction(revoke)

    async def cleanup_candidates(self, clock, *, limit: int = 100, expired_only: bool = False) -> list[AnonymousSession]:
        if not 1 <= limit <= 1000:
            raise ValueError("Cleanup batch limit must be between 1 and 1000.")
        def candidates(db):
            now = timestamp(clock)
            db.execute("""UPDATE anonymous_sessions SET expired_at=expires_at,
                       cleanup_state='pending', cleanup_eligible_at=expires_at WHERE owner_id IN
                       (SELECT owner_id FROM anonymous_sessions WHERE expires_at<=? AND expired_at IS NULL
                        AND revoked_at IS NULL ORDER BY expires_at, owner_id LIMIT ?)""", (now, limit))
            condition = "AND expired_at IS NOT NULL" if expired_only else ""
            rows = db.execute("SELECT * FROM anonymous_sessions WHERE cleanup_state='pending' AND cleanup_eligible_at<=? "
                              + condition + " ORDER BY cleanup_eligible_at, owner_id LIMIT ?", (now, limit)).fetchall()
            return [_model(row) for row in rows]
        return await self._transaction(candidates)

    async def fenced_write(self, owner, clock, mutation, *, commit_guard=None, growing=False):
        """Trusted synchronous adapter only; scope its SQL by the supplied owner ID.

        Active-session check and resource mutation share BEGIN IMMEDIATE. This
        is NOT a fence for files, Chroma, network calls or account resources.
        """
        import inspect
        from app.ownership import OwnerType, denied, require_identity
        require_identity(owner)
        if owner.owner_type != OwnerType.SESSION:
            raise denied()
        def write(db):
            now = timestamp(clock)
            self._expire(db,now,owner.owner_id,column="owner_id")
            active = db.execute("""SELECT 1 FROM anonymous_sessions WHERE owner_id=? AND expires_at>?
                     AND expired_at IS NULL AND revoked_at IS NULL AND cleanup_state='not_ready'""",
                     (owner.owner_id,now)).fetchone()
            if active is None:
                return False,None  # Commit materialized expiry/cleanup eligibility.
            db.execute("SAVEPOINT protected_resource_write")
            result = mutation(db,owner.owner_id)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise ValueError("A SQLite fence requires a finite synchronous mutation.")
            # A finite synchronous mutation can still cross a time deadline.
            # Roll back its writes, then durably materialize expiry outside the
            # savepoint. Revocation on other connections remains serialized.
            final_now = timestamp(clock)
            still_active = db.execute("""SELECT 1 FROM anonymous_sessions WHERE owner_id=? AND expires_at>?
                     AND expired_at IS NULL AND revoked_at IS NULL AND cleanup_state='not_ready'""",
                     (owner.owner_id,final_now)).fetchone()
            if still_active is None:
                db.execute("ROLLBACK TO protected_resource_write")
                db.execute("RELEASE protected_resource_write")
                self._expire(db,final_now,owner.owner_id,column="owner_id")
                return False,None
            if commit_guard is not None:
                commit_guard()
            db.execute("RELEASE protected_resource_write")
            return True,result
        active,result = await self._transaction(write, growing=growing)
        if not active:
            raise denied()
        return result
