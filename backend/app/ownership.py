"""Typed ownership contracts for future storage adapters, not resource migration."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
from pathlib import Path
import re

from fastapi import HTTPException

from app.sessions.repository import utc_now


class OwnerType(StrEnum):
    ACCOUNT = "account"
    SESSION = "session"


class ResourceKind(StrEnum):
    DOCUMENT = "documents"
    CONVERSATION = "conversations"
    MESSAGE = "messages"


class JobKind(StrEnum):
    INGESTION = "ingestion"
    CLEANUP = "cleanup"


@dataclass(frozen=True, slots=True, init=False)
class OwnerContext:
    owner_type: OwnerType
    owner_id: str
    authorized_until: datetime

    def __init__(self, *args, **kwargs):
        raise TypeError("Owner contexts must originate from verified authorization.")


def _issue_owner(owner_type: OwnerType, owner_id: str, authorized_until: datetime) -> OwnerContext:
    """Trusted server issuers only. This is not a deserialization interface."""
    if (type(owner_type) is not OwnerType or not isinstance(owner_id, str)
            or re.fullmatch(r"[A-Za-z0-9_]{1,64}", owner_id) is None
            or authorized_until.tzinfo is None or authorized_until.utcoffset() is None):
        raise ValueError("Invalid server owner identity.")
    context = object.__new__(OwnerContext)
    for name, value in (("owner_type", owner_type), ("owner_id", owner_id),
                        ("authorized_until", authorized_until.astimezone(timezone.utc))):
        object.__setattr__(context, name, value)
    return context


def denied() -> HTTPException:
    return HTTPException(401, {"code": "owner_authorization", "message": "Current authorization is required."},
                         headers={"Cache-Control": "no-store"})


def require_identity(owner: OwnerContext):
    if type(owner) is not OwnerContext:
        raise denied()


def require_current(owner: OwnerContext, *, clock=utc_now):
    require_identity(owner)
    if clock() >= owner.authorized_until:
        raise denied()


def not_found() -> HTTPException:
    return HTTPException(404, {"code": "resource_not_found", "message": "Resource not found."},
                         headers={"Cache-Control": "no-store"})


def _resource_id(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is None:
        raise not_found()
    return value


def _owner_hash(owner: OwnerContext) -> str:
    require_identity(owner)
    return _identity_hash(owner.owner_type, owner.owner_id)


def _identity_hash(owner_type: OwnerType, owner_id: str) -> str:
    return hashlib.sha256(b"DocMind owner namespace v1\0" + owner_type.value.encode()
                          + b"\0" + owner_id.encode()).hexdigest()


def _storage_namespace(owner_type: OwnerType, owner_id: str, kind: ResourceKind) -> str:
    return f"dm_v1_{owner_type.value}_{_identity_hash(owner_type, owner_id)}_{kind.value}_v1"


def namespace(owner: OwnerContext, kind: ResourceKind, *, clock=utc_now) -> str:
    require_current(owner, clock=clock)
    if type(kind) is not ResourceKind:
        raise ValueError("Use a server-selected resource kind.")
    return _storage_namespace(owner.owner_type, owner.owner_id, kind)


@dataclass(frozen=True, slots=True)
class OwnerScope:
    owner_type: OwnerType
    owner_id: str
    kind: ResourceKind
    namespace: str


@dataclass(frozen=True, slots=True)
class ResourceKey:
    owner_type: OwnerType
    owner_id: str
    kind: ResourceKind
    resource_id: str
    namespace: str


@dataclass(frozen=True, slots=True)
class OwnedResource:
    """Minimal descriptor produced by a scoped storage adapter, never HTTP input."""
    key: ResourceKey
    state: str
    retrievable: bool = True


Lookup = Callable[[ResourceKey], Awaitable[OwnedResource | None]]
Revalidate = Callable[[OwnerContext], Awaitable[OwnerContext]]


def owner_scope(owner: OwnerContext, kind: ResourceKind, *, clock=utc_now) -> OwnerScope:
    require_current(owner, clock=clock)
    return OwnerScope(owner.owner_type, owner.owner_id, kind, namespace(owner, kind, clock=clock))


def resource_key(owner: OwnerContext, kind: ResourceKind, resource_id: str, *, clock=utc_now) -> ResourceKey:
    require_current(owner, clock=clock)
    return ResourceKey(owner.owner_type, owner.owner_id, kind, _resource_id(resource_id),
                       namespace(owner, kind, clock=clock))


async def _refresh(owner: OwnerContext, revalidate: Revalidate, clock) -> OwnerContext:
    require_identity(owner)
    current = await revalidate(owner)
    require_current(current, clock=clock)
    if (current.owner_type, current.owner_id) != (owner.owner_type, owner.owner_id):
        raise denied()
    return current


async def _read(key: ResourceKey, lookup: Lookup) -> OwnedResource:
    try:
        record = await lookup(key)
    except Exception:
        raise HTTPException(503, {"code": "resource_store_unavailable", "message": "Resource storage is unavailable."},
                            headers={"Cache-Control": "no-store"}) from None
    if type(record) is not OwnedResource or record.key != key:
        raise not_found()
    return record


async def authorize_resource(owner: OwnerContext, kind: ResourceKind, resource_id: str,
                             lookup: Lookup, *, revalidate: Revalidate, clock=utc_now) -> OwnedResource:
    """Lookup must constrain ALL key fields in storage, not fetch by ID alone."""
    current = await _refresh(owner, revalidate, clock)
    record = await _read(resource_key(current, kind, resource_id, clock=clock), lookup)
    await _refresh(current, revalidate, clock)
    return record


async def authorize_listing(owner: OwnerContext, kind: ResourceKind,
                            lookup: Callable[[OwnerScope, int], Awaitable[Sequence[OwnedResource]]],
                            *, revalidate: Revalidate, limit: int = 100, clock=utc_now) -> tuple[OwnedResource, ...]:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Listing limit must be between one and 100.")
    current = await _refresh(owner, revalidate, clock)
    scope = owner_scope(current, kind, clock=clock)
    try:
        records = await lookup(scope, limit)
    except Exception:
        raise HTTPException(503, {"code": "resource_store_unavailable", "message": "Resource storage is unavailable."},
                            headers={"Cache-Control": "no-store"}) from None
    if not isinstance(records, (list, tuple)) or len(records) > limit:
        raise not_found()
    for record in records:
        if (type(record) is not OwnedResource or type(record.key) is not ResourceKey or
                record.key != resource_key(current, kind, record.key.resource_id, clock=clock)):
            raise not_found()
    await _refresh(current, revalidate, clock)
    return tuple(records)


@dataclass(frozen=True, slots=True, init=False)
class AuthorizedSelection:
    owner_type: OwnerType
    owner_id: str
    namespace: str
    document_ids: tuple[str, ...]

    def __init__(self, *args, **kwargs):
        raise TypeError("Selections must originate from scoped document authorization.")


async def authorize_selection(owner: OwnerContext, identifiers: Sequence[str], lookup: Lookup,
                              *, revalidate: Revalidate, clock=utc_now) -> AuthorizedSelection:
    if (not isinstance(identifiers, (list, tuple)) or not 1 <= len(identifiers) <= 100
            or any(not isinstance(item, str) for item in identifiers)):
        raise HTTPException(422, {"code": "invalid_selection", "message": "Select one through 100 distinct documents."})
    if len(set(identifiers)) != len(identifiers):
        raise HTTPException(422, {"code": "invalid_selection", "message": "Select one through 100 distinct documents."})
    current = await _refresh(owner, revalidate, clock)
    for identifier in identifiers:
        record = await _read(resource_key(current, ResourceKind.DOCUMENT, identifier, clock=clock), lookup)
        if record.state != "ready" or not record.retrievable:
            raise not_found()
    await _refresh(current, revalidate, clock)
    selection = object.__new__(AuthorizedSelection)
    for name, value in (("owner_type", current.owner_type), ("owner_id", current.owner_id),
                        ("namespace", namespace(current, ResourceKind.DOCUMENT, clock=clock)),
                        ("document_ids", tuple(identifiers))):
        object.__setattr__(selection, name, value)
    return selection


def owner_metadata(owner: OwnerContext, *, clock=utc_now) -> dict:
    require_current(owner, clock=clock)
    return {"owner_type": owner.owner_type.value, "owner_id": owner.owner_id,
            "owner_namespace": namespace(owner, ResourceKind.DOCUMENT, clock=clock)}


def vector_filter(owner: OwnerContext, selection: AuthorizedSelection, *, clock=utc_now) -> dict:
    require_current(owner, clock=clock)
    if (type(selection) is not AuthorizedSelection or not selection.document_ids
            or (selection.owner_type, selection.owner_id, selection.namespace) !=
            (owner.owner_type, owner.owner_id, namespace(owner, ResourceKind.DOCUMENT, clock=clock))):
        raise HTTPException(422, {"code": "invalid_selection", "message": "An authorized document selection is required."})
    return {"$and": [{key: {"$eq": value}} for key, value in owner_metadata(owner, clock=clock).items()]
            + [{"document_id": {"$in": list(selection.document_ids)}}]}


def owner_directory(owner: OwnerContext, root: Path, *, clock=utc_now) -> Path:
    require_current(owner, clock=clock)
    root = Path(root)
    if not root.is_absolute():
        raise ValueError("Use an absolute trusted storage root.")
    base = root.resolve()
    directory = base / "dm_v1" / owner.owner_type.value / _owner_hash(owner)
    if directory.resolve() != directory:
        raise ValueError("Unsafe owner storage namespace.")
    return directory


def pdf_path(owner: OwnerContext, root: Path, resource: OwnedResource, *, clock=utc_now) -> Path:
    if type(resource) is not OwnedResource or type(resource.key) is not ResourceKey or resource.key != resource_key(
            owner, ResourceKind.DOCUMENT, resource.key.resource_id, clock=clock):
        raise not_found()
    path = owner_directory(owner, root, clock=clock) / (hashlib.sha256(resource.key.resource_id.encode()).hexdigest() + ".pdf")
    if path.resolve() != path:
        raise ValueError("Unsafe PDF storage namespace.")
    return path


def job_namespace(owner: OwnerContext, purpose: JobKind, *, clock=utc_now) -> str:
    require_current(owner, clock=clock)
    if type(purpose) is not JobKind:
        raise ValueError("Use a server-selected job purpose.")
    return f"dm_v1:{owner.owner_type.value}:{_owner_hash(owner)}:{purpose.value}"
