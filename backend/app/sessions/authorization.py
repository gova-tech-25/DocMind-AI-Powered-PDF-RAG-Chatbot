"""Authorize anonymous sessions and revalidate their owner contexts."""

from fastapi import Request

from app.config import Settings, get_settings
from app.ownership import OwnerContext, OwnerType, _issue_owner, denied, require_identity
from app.sessions.http import cookie_credential, error, require_csrf, validate_session_request
from app.sessions.repository import SessionStoreUnavailable
from app.sessions.service import AnonymousSessionService


def _unavailable():
    return error(503, "session_store_unavailable", "Session storage is temporarily unavailable.", retry=1)


class SessionAuthorizer:
    def __init__(self, service: AnonymousSessionService, settings: Settings):
        self.service = service
        self.settings = settings

    async def authorize(self, request: Request, *, mutation: bool | None = None) -> OwnerContext:
        validate_session_request(request, self.settings)
        credential = cookie_credential(request)
        if credential is None:
            raise denied()
        # Callers may require CSRF for an extra operation, never opt an unsafe
        # HTTP method out of the default policy.
        if mutation is True or request.method not in {"GET", "HEAD", "OPTIONS"}:
            require_csrf(request, self.settings, credential)
        try:
            session = await self.service.lookup_active(credential)
        except SessionStoreUnavailable:
            raise _unavailable() from None
        if session is None:
            raise denied()
        return _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)

    async def revalidate(self, owner: OwnerContext) -> OwnerContext:
        require_identity(owner)
        if owner.owner_type != OwnerType.SESSION:
            raise denied()
        try:
            session = await self.service.lookup_active_owner(owner.owner_id)
        except SessionStoreUnavailable:
            raise _unavailable() from None
        if session is None:
            raise denied()
        return _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)


def session_authorizer(request: Request) -> SessionAuthorizer:
    try:
        return SessionAuthorizer(request.app.state.anonymous_sessions, get_settings())
    except AttributeError:
        raise _unavailable() from None


async def require_session_owner(request: Request) -> OwnerContext:
    return await session_authorizer(request).authorize(request)


async def authorize_session_upload(request: Request) -> OwnerContext:
    """Check the active session and CSRF before parsing the upload body."""
    return await session_authorizer(request).authorize(request, mutation=True)
