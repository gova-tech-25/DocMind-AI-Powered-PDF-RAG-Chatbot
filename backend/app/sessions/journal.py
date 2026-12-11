"""Durable, credential-free cleanup claims; all transitions share session SQLite."""

from dataclasses import dataclass
from enum import StrEnum
import re
from uuid import uuid4


class FailureCategory(StrEnum):
    DRAIN = "writers_active"
    HANDLER = "handler_failed"
    TIMEOUT = "handler_timeout"
    VERIFY = "verification_failed"
    INTERRUPTED = "interrupted"
    SHUTDOWN = "shutdown"


SCHEMA = """
CREATE TABLE session_cleanup_jobs (
    owner_id TEXT PRIMARY KEY NOT NULL REFERENCES anonymous_sessions(owner_id),
    state TEXT NOT NULL CHECK(state IN ('pending','claimed','retry','complete')),
    eligible_at INTEGER NOT NULL CHECK(eligible_at>=0),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
    next_attempt_at INTEGER NOT NULL CHECK(next_attempt_at>=eligible_at),
    failure TEXT CHECK(failure IN ('writers_active','handler_failed','handler_timeout',
                                  'verification_failed','interrupted','shutdown')),
    claim_token TEXT,
    lease_until INTEGER,
    outcome TEXT CHECK(outcome IN ('no_stores','verified_absent','legacy_complete')),
    CHECK((state='claimed' AND claim_token IS NOT NULL AND lease_until IS NOT NULL)
       OR (state!='claimed' AND claim_token IS NULL AND lease_until IS NULL)),
    CHECK((state='complete' AND outcome IS NOT NULL) OR (state!='complete' AND outcome IS NULL))
)
"""
TRIGGER = """
CREATE TRIGGER session_cleanup_eligibility AFTER UPDATE ON anonymous_sessions
WHEN NEW.expired_at IS NOT NULL OR NEW.revoked_at IS NOT NULL
BEGIN
    INSERT INTO session_cleanup_jobs(owner_id,state,eligible_at,next_attempt_at,outcome)
    VALUES(NEW.owner_id,CASE WHEN NEW.cleanup_state='complete' THEN 'complete' ELSE 'pending' END,
           NEW.cleanup_eligible_at,NEW.cleanup_eligible_at,
           CASE WHEN NEW.cleanup_state='complete' THEN 'legacy_complete' ELSE NULL END)
    ON CONFLICT(owner_id) DO NOTHING;
END
"""


def migrate(db):
    db.execute(SCHEMA)
    db.execute("CREATE INDEX cleanup_due ON session_cleanup_jobs(state,next_attempt_at,owner_id)")
    db.execute(TRIGGER)
    db.execute("""INSERT INTO session_cleanup_jobs(owner_id,state,eligible_at,next_attempt_at,outcome)
                  SELECT owner_id,CASE WHEN cleanup_state='complete' THEN 'complete' ELSE 'pending' END,
                         cleanup_eligible_at,cleanup_eligible_at,
                         CASE WHEN cleanup_state='complete' THEN 'legacy_complete' ELSE NULL END
                  FROM anonymous_sessions WHERE expired_at IS NOT NULL OR revoked_at IS NOT NULL""")


@dataclass(frozen=True, slots=True)
class CleanupClaim:
    owner_id: str
    token: str
    lease_until: int
    attempts: int


def _limit(value):
    if type(value) is not int or not 1 <= value <= 1000:
        raise ValueError("Use a bounded cleanup batch.")


class CleanupJournal:
    def __init__(self, repository, clock):
        self.repository = repository
        self.clock = clock

    def _now(self):
        from app.sessions.repository import timestamp
        return timestamp(self.clock)

    async def recover(self, *, limit=100, retry_seconds=5):
        _limit(limit)
        if not 0 < retry_seconds <= 3600:
            raise ValueError("Use bounded recovery backoff.")
        def recover(db):
            now = self._now()
            return db.execute("""UPDATE session_cleanup_jobs SET state='retry',failure='interrupted',
                     next_attempt_at=?,claim_token=NULL,lease_until=NULL WHERE owner_id IN
                     (SELECT owner_id FROM session_cleanup_jobs WHERE state='claimed' AND lease_until<=?
                      ORDER BY lease_until,owner_id LIMIT ?)""",
                     (now + int(retry_seconds*1_000_000), now, limit)).rowcount
        return await self.repository._transaction(recover)

    async def claim(self, *, lease_seconds=30):
        if not 1 <= lease_seconds <= 86400:
            raise ValueError("Use a bounded cleanup lease.")
        token = uuid4().hex
        def claim(db):
            now = self._now()
            row = db.execute("""SELECT j.owner_id,j.attempts FROM session_cleanup_jobs j
                     JOIN anonymous_sessions s ON s.owner_id=j.owner_id
                     WHERE j.state IN ('pending','retry') AND j.next_attempt_at<=?
                     AND (s.expired_at IS NOT NULL OR s.revoked_at IS NOT NULL)
                     ORDER BY j.next_attempt_at,j.owner_id LIMIT 1""", (now,)).fetchone()
            if row is None:
                return None
            if re.fullmatch(r"anon_[a-f0-9]{32}", row['owner_id']) is None:
                from app.sessions.repository import SessionStoreUnavailable
                raise SessionStoreUnavailable()
            lease = now + int(lease_seconds*1_000_000)
            attempts = min(row['attempts']+1, 2_147_483_647)
            db.execute("""UPDATE session_cleanup_jobs SET state='claimed',attempts=?,claim_token=?,
                          lease_until=?,failure=NULL WHERE owner_id=?""", (attempts,token,lease,row['owner_id']))
            return CleanupClaim(row['owner_id'],token,lease,attempts)
        return await self.repository._transaction(claim)

    def _valid(self, db, claim, now):
        if type(claim) is not CleanupClaim:
            return False
        return db.execute("""SELECT 1 FROM session_cleanup_jobs j JOIN anonymous_sessions s USING(owner_id)
                 WHERE j.owner_id=? AND j.claim_token=? AND j.state='claimed' AND j.lease_until>?
                 AND (s.expired_at IS NOT NULL OR s.revoked_at IS NOT NULL)""",
                 (claim.owner_id,claim.token,now)).fetchone() is not None

    async def current(self, claim):
        return await self.repository._transaction(lambda db:self._valid(db,claim,self._now()))

    async def reopen_unverified(self, *, limit=100):
        """Older outcomes did not verify both physical stores."""
        _limit(limit)

        def reopen(db):
            rows = db.execute("""SELECT j.owner_id FROM session_cleanup_jobs j
                JOIN anonymous_sessions s USING(owner_id)
                WHERE j.state='complete' AND j.outcome IN ('no_stores','legacy_complete')
                  AND s.cleanup_state='complete' AND (s.expired_at IS NOT NULL OR s.revoked_at IS NOT NULL)
                ORDER BY j.eligible_at,j.owner_id LIMIT ?""", (limit,)).fetchall()
            now = self._now()
            for row in rows:
                owner_id = row["owner_id"]
                db.execute("""UPDATE session_cleanup_jobs SET state='pending',outcome=NULL,
                    next_attempt_at=MAX(eligible_at,?) WHERE owner_id=?""", (now, owner_id))
                db.execute("UPDATE anonymous_sessions SET cleanup_state='pending' WHERE owner_id=?", (owner_id,))
            return len(rows)
        return await self.repository._transaction(reopen)

    async def retry(self, claim, failure: FailureCategory, *, base_seconds=5, max_seconds=3600):
        if type(failure) is not FailureCategory or not 0 < base_seconds <= max_seconds <= 86400:
            raise ValueError("Use sanitized failures and bounded retry delays.")
        def retry(db):
            now = self._now()
            if not self._valid(db,claim,now):
                return False
            delay = min(max_seconds, base_seconds * 2 ** min(claim.attempts-1, 20))
            db.execute("""UPDATE session_cleanup_jobs SET state='retry',next_attempt_at=?,failure=?,
                          claim_token=NULL,lease_until=NULL WHERE owner_id=?""",
                       (now+int(delay*1_000_000),failure.value,claim.owner_id))
            return True
        return await self.repository._transaction(retry)

    async def complete(self, claim, *, no_stores=False, remove_resources=False):
        if remove_resources and no_stores:
            raise ValueError("External resources must be verified before SQLite cleanup.")

        def complete(db):
            if not self._valid(db,claim,self._now()):
                return False
            if remove_resources:
                # Foreign keys cascade to message payloads, citations, query replay
                # envelopes and selections. Failure leaves the owner claim retryable.
                db.execute("DELETE FROM temporary_conversations WHERE owner_id=?", (claim.owner_id,))
                db.execute("DELETE FROM temporary_documents WHERE owner_id=?", (claim.owner_id,))
            for table in ("temporary_documents", "temporary_conversations", "temporary_messages",
                          "temporary_selections"):
                if db.execute(f"SELECT 1 FROM {table} WHERE owner_id=? LIMIT 1",
                              (claim.owner_id,)).fetchone():
                    if remove_resources:
                        from app.sessions.repository import SessionStoreUnavailable
                        raise SessionStoreUnavailable()
                    return False
            db.execute("""UPDATE session_cleanup_jobs SET state='complete',outcome=?,failure=NULL,
                          claim_token=NULL,lease_until=NULL WHERE owner_id=?""",
                       ('no_stores' if no_stores else 'verified_absent',claim.owner_id))
            db.execute("UPDATE anonymous_sessions SET cleanup_state='complete' WHERE owner_id=?",(claim.owner_id,))
            return True
        return await self.repository._transaction(complete)

    async def diagnostics(self):
        def diagnostics(db):
            rows = db.execute("SELECT state,COUNT(*) n FROM session_cleanup_jobs GROUP BY state").fetchall()
            counts = {state:0 for state in ('pending','claimed','retry','complete')}
            counts.update({row['state']:row['n'] for row in rows})
            row = db.execute("SELECT MIN(eligible_at) oldest,SUM(attempts) attempts FROM session_cleanup_jobs WHERE state!='complete'").fetchone()
            counts['oldest_pending_seconds'] = max(0,(self._now()-row['oldest'])/1_000_000) if row['oldest'] is not None else 0
            counts['pending_attempts'] = row['attempts'] or 0
            return counts
        return await self.repository._transaction(diagnostics)

    async def purge_completed(self, *, retention_seconds=86400, limit=100, require_verified=False):
        """Bound metadata retention, only after confirmed terminal cleanup.

        Retention is measured from terminal eligibility, not visitor activity.
        No pending/retry/claimed obligation or active session may be removed.
        """
        _limit(limit)
        if not 3600 <= retention_seconds <= 604800:
            raise ValueError("Use bounded completed-metadata retention.")
        def purge(db):
            cutoff = self._now()-int(retention_seconds*1_000_000)
            owners = db.execute("""SELECT j.owner_id FROM session_cleanup_jobs j
                     JOIN anonymous_sessions s USING(owner_id) WHERE j.state='complete'
                     AND s.cleanup_state='complete' AND j.eligible_at<=?
                     AND (NOT ? OR j.outcome='verified_absent')
                     AND (s.expired_at IS NOT NULL OR s.revoked_at IS NOT NULL)
                     ORDER BY j.eligible_at,j.owner_id LIMIT ?""",(cutoff,require_verified,limit)).fetchall()
            for row in owners:
                db.execute("DELETE FROM session_cleanup_jobs WHERE owner_id=?",(row['owner_id'],))
                db.execute("DELETE FROM anonymous_sessions WHERE owner_id=?",(row['owner_id'],))
            return len(owners)
        return await self.repository._transaction(purge)
