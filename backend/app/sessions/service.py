"""Anonymous lifecycle API for trusted callers; not wired to account endpoints."""

import base64
from collections.abc import Callable
from datetime import datetime
import hashlib
import re
import secrets
from uuid import uuid4

from app.sessions.models import AnonymousSession, CreatedSession, SessionStatus
from app.sessions.repository import SessionCollision, SessionRepository, utc_now


def credential_digest(credential: str) -> bytes | None:
    if not isinstance(credential, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", credential) is None:
        return None
    raw = base64.urlsafe_b64decode(credential + "=")
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).rstrip(b"=").decode() != credential:
        return None
    return hashlib.sha256(b"DocMind anonymous session v1\0" + credential.encode("ascii")).digest()


def _active(session: AnonymousSession | None) -> AnonymousSession | None:
    return session if session is not None and session.status == SessionStatus.ACTIVE else None


class AnonymousSessionService:
    def __init__(self, repository: SessionRepository, *, inactivity_seconds: int = 3600,
                 clock: Callable[[], datetime] = utc_now, on_terminal: Callable[[str], None] | None = None):
        if not isinstance(inactivity_seconds, int) or isinstance(inactivity_seconds, bool) or not 1 <= inactivity_seconds <= 31_536_000:
            raise ValueError("Session inactivity must be 1 through 31536000 seconds.")
        self.repository = repository
        self.inactivity_seconds = inactivity_seconds
        self.clock = clock
        self.on_terminal = on_terminal

    def _checked(self, session):
        if session is not None and session.status != SessionStatus.ACTIVE and self.on_terminal is not None:
            self.on_terminal(session.owner_id)
        return _active(session)

    async def create(self, *, max_records: int | None = None, max_active: int | None = None) -> CreatedSession:
        for _ in range(3):
            credential = secrets.token_urlsafe(32)
            owner_id = "anon_" + uuid4().hex
            try:
                session = await self.repository.create(owner_id, credential_digest(credential), self.clock,
                                                       self.inactivity_seconds, max_records=max_records, max_active=max_active)
                return CreatedSession(session, credential)
            except SessionCollision:
                continue
        raise SessionCollision()

    async def lookup_active(self, credential: str) -> AnonymousSession | None:
        digest = credential_digest(credential)
        if digest is None:
            return None
        return self._checked(await self.repository.lookup(digest, self.clock))

    async def lookup_active_owner(self, owner_id: str) -> AnonymousSession | None:
        if not isinstance(owner_id, str) or re.fullmatch(r"anon_[a-f0-9]{32}", owner_id) is None:
            return None
        return self._checked(await self.repository.lookup_owner(owner_id, self.clock))

    async def renew_for_activity(self, credential: str) -> AnonymousSession | None:
        digest = credential_digest(credential)
        if digest is None:
            return None
        return await self.repository.renew(digest, self.clock, self.inactivity_seconds)

    async def revoke(self, credential: str) -> AnonymousSession | None:
        digest = credential_digest(credential)
        if digest is None:
            return None
        session = await self.repository.revoke(digest, self.clock)
        self._checked(session)
        return session

    async def expired_sessions(self, *, limit: int = 100) -> list[AnonymousSession]:
        return await self.repository.cleanup_candidates(self.clock, limit=limit, expired_only=True)

    async def cleanup_candidates(self, *, limit: int = 100) -> list[AnonymousSession]:
        return await self.repository.cleanup_candidates(self.clock, limit=limit)
