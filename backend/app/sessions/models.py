"""Immutable session metadata, independent of account/Beanie ownership models."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class SessionStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class CleanupState(StrEnum):
    NOT_READY = "not_ready"
    PENDING = "pending"
    COMPLETE = "complete"


@dataclass(frozen=True, slots=True)
class AnonymousSession:
    owner_id: str
    credential_digest: bytes = field(repr=False)
    created_at: datetime
    last_activity_at: datetime
    expires_at: datetime
    expired_at: datetime | None
    revoked_at: datetime | None
    cleanup_state: CleanupState
    cleanup_eligible_at: datetime | None

    @property
    def status(self) -> SessionStatus:
        """Repository operations first materialize expiration at their clock time."""
        if self.revoked_at is not None:
            return SessionStatus.REVOKED
        return SessionStatus.EXPIRED if self.expired_at is not None else SessionStatus.ACTIVE


@dataclass(frozen=True, slots=True)
class CreatedSession:
    session: AnonymousSession
    credential: str = field(repr=False)
