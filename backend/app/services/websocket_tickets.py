"""Shared, single-use authorization for WebSocket query connections."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from ipaddress import ip_address
import re
from secrets import token_urlsafe
from time import time

from pymongo import ReadPreference, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern

from app.config import get_settings
from app.database import get_refresh_sessions, get_websocket_ticket_limits, get_websocket_tickets
from app.models import User
from app.services.auth_service import get_user_by_id

QUERY_PROTOCOL = "docmind.query.v1"
TICKET_PREFIX = "docmind.ticket."
PURPOSE = "websocket-query"
ISSUANCE_LIMIT = 10
WINDOW_SECONDS = 60
STORE_TIMEOUT = 2.0
SESSION_CHECK_INTERVAL = 2.0
STORE_ERRORS = (PyMongoError, TimeoutError, RuntimeError)
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_TICKET_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")
_SESSION_FORMAT = re.compile(r"[a-f0-9]{32}")


class TicketRateLimit(Exception):
    """The authenticated account used its ticket quota for this window."""


@dataclass(frozen=True)
class TicketGrant:
    user_id: str
    session_id: str
    chat_id: str
    access_expires_at: int


def transport_allowed(scheme: str, hostname: str | None, client_host: str | None = None) -> bool:
    if scheme in {"https", "wss"}:
        return True
    if (not get_settings().ws_allow_insecure_local or scheme not in {"http", "ws"}
            or hostname not in LOOPBACK_HOSTS or client_host is None):
        return False
    try:
        return ip_address(client_host).is_loopback
    except ValueError:
        return False


def ticket_from_protocols(protocols: list[str]) -> str | None:
    if len(protocols) != 2 or QUERY_PROTOCOL not in protocols:
        return None
    credential = next((value for value in protocols if value.startswith(TICKET_PREFIX)), "")
    ticket = credential.removeprefix(TICKET_PREFIX)
    return ticket if _TICKET_FORMAT.fullmatch(ticket) else None


def grant_from_access_claims(claims: dict, user_id: str, chat_id: str) -> TicketGrant | None:
    sid, exp = claims.get("sid"), claims.get("exp")
    if (claims.get("type") != "access" or claims.get("sub") != user_id
            or not isinstance(sid, str) or not _SESSION_FORMAT.fullmatch(sid)
            or type(exp) is not int or not time() < exp <= 253402300799):
        return None
    return TicketGrant(user_id, sid, chat_id, exp)


async def session_active(grant: TicketGrant) -> bool:
    now = datetime.now(timezone.utc)
    if now.timestamp() >= grant.access_expires_at:
        return False
    sessions = get_refresh_sessions().with_options(
        read_preference=ReadPreference.PRIMARY,
        read_concern=ReadConcern("majority"),
    )
    session = await asyncio.wait_for(sessions.find_one(
        {"_id": grant.session_id, "user_id": grant.user_id, "expires_at": {"$gt": now}},
        projection={"_id": 1},
    ), STORE_TIMEOUT)
    return session is not None and time() < grant.access_expires_at


async def authorized_user(grant: TicketGrant) -> User | None:
    """Check the live session and account within one store deadline."""
    remaining = grant.access_expires_at - time()
    if remaining <= 0:
        return None
    async with asyncio.timeout(min(STORE_TIMEOUT, remaining)):
        if not await session_active(grant):
            return None
        user = await get_user_by_id(grant.user_id)
        if user is not None and user.is_active and time() < grant.access_expires_at:
            return user
        return None


async def wait_until_unauthorized(grant: TicketGrant) -> None:
    while True:
        await asyncio.sleep(min(SESSION_CHECK_INTERVAL, max(0.0, grant.access_expires_at - time())))
        try:
            if await authorized_user(grant) is None:
                return
        except STORE_ERRORS:
            return


def _digest(ticket: str) -> str:
    return sha256(ticket.encode("ascii")).hexdigest()


async def _reserve_issue(user_id: str, now: datetime) -> None:
    window = int(now.timestamp()) // WINDOW_SECONDS
    limits = get_websocket_ticket_limits()
    key = {"_id": f"{user_id}:{window}"}
    update = {
        "$inc": {"count": 1},
        "$setOnInsert": {"expires_at": datetime.fromtimestamp((window + 2) * WINDOW_SECONDS, timezone.utc)},
    }
    try:
        record = await limits.find_one_and_update(
            key, update, upsert=True, return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        record = await limits.find_one_and_update(key, update, return_document=ReturnDocument.AFTER)
    if record is None or record["count"] > ISSUANCE_LIMIT:
        raise TicketRateLimit


async def _issue(grant: TicketGrant) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    await _reserve_issue(grant.user_id, now)
    expires_at = min(
        now + timedelta(seconds=get_settings().ws_ticket_ttl_seconds),
        datetime.fromtimestamp(grant.access_expires_at, timezone.utc),
    )
    ticket = token_urlsafe(32)
    await get_websocket_tickets().insert_one({
        "_id": _digest(ticket),
        "user_id": grant.user_id,
        "session_id": grant.session_id,
        "chat_id": grant.chat_id,
        "purpose": PURPOSE,
        "access_expires_at": grant.access_expires_at,
        "expires_at": expires_at,
    })
    return ticket, expires_at


async def issue_ticket(grant: TicketGrant) -> tuple[str, datetime]:
    return await asyncio.wait_for(_issue(grant), STORE_TIMEOUT)


async def consume_ticket(ticket: str, chat_id: str) -> TicketGrant | None:
    record = await asyncio.wait_for(get_websocket_tickets().find_one_and_delete({
        "_id": _digest(ticket),
        "chat_id": chat_id,
        "purpose": PURPOSE,
        "$expr": {"$gt": ["$expires_at", "$$NOW"]},
    }), STORE_TIMEOUT)
    if record is None:
        return None
    return TicketGrant(record["user_id"], record["session_id"], chat_id, record["access_expires_at"])
