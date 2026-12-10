"""Explicit anonymous/account authorization adapters; no public routes or fallback."""

from datetime import datetime, timezone

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials

from app.config import Settings, get_settings
from app.core.security import get_current_user, security
from app.models import User
from app.ownership import OwnerContext, OwnerType, _issue_owner, denied, require_identity
from app.services.auth_service import decode_token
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
    """Inject into UploadAdmission.authorize for FUTURE routes, before parsing.

    An endpoint must revalidate after the body and before protected writes.
    Production upload routes continue using their original account callback.
    """
    return await session_authorizer(request).authorize(request, mutation=True)


def _account_context(user: User, credentials: HTTPAuthorizationCredentials | None) -> OwnerContext:
    try:
        claims = decode_token(credentials.credentials) if credentials else {}
        if (claims.get("type") != "access" or claims.get("sub") != str(user.id)
                or type(claims.get("exp")) is not int):
            raise ValueError
        deadline = datetime.fromtimestamp(claims["exp"], timezone.utc)
        return _issue_owner(OwnerType.ACCOUNT, str(user.id), deadline)
    except (ValueError, OverflowError, OSError):
        raise denied() from None


async def require_account_owner(user: User = Depends(get_current_user),
                                credentials: HTTPAuthorizationCredentials | None = Depends(security)) -> OwnerContext:
    # Reuse account auth (one User lookup). The second local JWT decode extracts
    # its verified deadline; no account identity comes from anonymous cookies.
    return _account_context(user, credentials)


async def revalidate_account_owner(owner: OwnerContext, credentials: HTTPAuthorizationCredentials) -> OwnerContext:
    require_identity(owner)
    if owner.owner_type != OwnerType.ACCOUNT:
        raise denied()
    current = _account_context(await get_current_user(credentials), credentials)
    if current.owner_id != owner.owner_id:
        raise denied()
    return current
