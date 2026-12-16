"""Opt-in conversation management for an explicitly created anonymous session."""

import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.ownership import OwnerContext, not_found
from app.sessions.authorization import require_session_owner
from app.sessions.http import error
from app.sessions.repository import SessionStoreUnavailable
from app.sessions.resources import ConversationCapacityReached

CHAT_PATTERN = r"^chat_[0-9a-f]{32}$"
DOC_PATTERN = r"^doc_[0-9a-f]{32}$"
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                        max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$")]
DocumentID = Annotated[str, StringConstraints(pattern=DOC_PATTERN)]


class ConversationRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def guarded(request: Request):
            try:
                with request.app.state.session_http_admission.claim():
                    request.state.conversation_owner = await require_session_owner(request)
                    return await original(request)
            except RequestValidationError:
                # FastAPI's default validation details can echo the submitted payload.
                raise error(422, "conversation_input", "Invalid conversation input.") from None
            except SessionStoreUnavailable:
                raise error(503, "session_store_unavailable", "Session storage is temporarily unavailable.",
                            retry=1) from None

        return guarded


router = APIRouter(prefix="/session/conversations", tags=["anonymous conversations"],
                   route_class=ConversationRoute)


class RenameConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title


class CreateConversation(RenameConversation):
    title: Title = "New conversation"


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_ids: list[DocumentID] = Field(max_length=100)


class QuerySelection(Selection):
    revision: str | None = None
    generation_available: bool | None = None


class ConversationView(BaseModel):
    id: str
    title: str
    created_at: int
    updated_at: int


class ConversationPage(BaseModel):
    items: list[ConversationView]
    next_after: str | None


class CitationView(BaseModel):
    file: str
    page: int
    document_id: str | None = None
    excerpt: str | None = None
    rank: int | None = None


class MessageView(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    citations: list[CitationView]
    created_at: int
    response_mode: Literal["retrieval", "generation"] | None = None
    query_request_id: str | None = None
    outcome: Literal["evidence", "no_evidence"] | None = None
    generation_status: Literal["answered", "partial", "conflicting", "ambiguous", "insufficient_evidence"] | None = None


class HistoryPage(BaseModel):
    items: list[MessageView]
    next_after: int | None
    next_before: int | None = None


def _owner(request: Request) -> OwnerContext:
    return request.state.conversation_owner


Owner = Annotated[OwnerContext, Depends(_owner)]


def _identifier(identifier: str) -> str:
    if not re.fullmatch(CHAT_PATTERN, identifier):
        raise not_found()
    return identifier


@router.post("", response_model=ConversationView, status_code=201)
async def create(request: Request, owner: Owner, data: CreateConversation = CreateConversation()):
    try:
        return await request.app.state.session_conversations.create(
            owner, title=data.title, max_conversations=request.app.state.conversations_per_session)
    except ConversationCapacityReached:
        raise error(409, "conversation_capacity", "The session conversation limit was reached.") from None


@router.get("", response_model=ConversationPage)
async def list_conversations(request: Request, owner: Owner,
                             after: Annotated[str | None, Query(pattern=CHAT_PATTERN)] = None,
                             limit: Annotated[int, Query(ge=1, le=100)] = 25):
    rows = await request.app.state.session_conversations.list_page(owner, after=after, limit=limit)
    return {"items": rows, "next_after": rows[-1]["id"] if len(rows) == limit else None}


@router.get("/{identifier}", response_model=ConversationView)
async def metadata(request: Request, owner: Owner, identifier: str):
    return await request.app.state.session_conversations.get(owner, _identifier(identifier))


@router.patch("/{identifier}", response_model=ConversationView)
async def rename(request: Request, owner: Owner, identifier: str, data: RenameConversation):
    return await request.app.state.session_conversations.rename(owner, _identifier(identifier), data.title)


@router.delete("/{identifier}", status_code=204, response_class=Response)
async def delete(request: Request, owner: Owner, identifier: str):
    await request.app.state.session_conversations.delete(owner, _identifier(identifier))
    return Response(status_code=204)


@router.get("/{identifier}/messages", response_model=HistoryPage, response_model_exclude_unset=True)
async def history(request: Request, owner: Owner, identifier: str,
                  after: Annotated[int, Query(ge=0, lt=2**63)] = 0,
                  limit: Annotated[int, Query(ge=1, le=20)] = 10,
                  latest: bool = False,
                  before: Annotated[int | None, Query(gt=0, lt=2**63)] = None):
    identifier = _identifier(identifier)
    messages = request.app.state.session_messages
    if latest:
        if after:
            raise error(422, "conversation_input", "Invalid conversation cursor.")
        rows = await messages.recent_page(owner, identifier, before=before, limit=limit)
    else:
        if before is not None:
            raise error(422, "conversation_input", "Invalid conversation cursor.")
        rows = await messages.list_page(owner, identifier, after=after, limit=limit)
    for row in rows:
        if "query_state" in row:
            result = row["query_state"]["result"]
            row["response_mode"] = result["mode"]
            if latest:
                row["query_request_id"] = row["request_id"]
                row["outcome"] = result["outcome"]
                if "generation_status" in result:
                    row["generation_status"] = result["generation_status"]
        for citation in row["citations"]:
            document_id = citation.get("document_id")
            if document_id is not None and not re.fullmatch(DOC_PATTERN, document_id):
                citation["document_id"] = None
    if latest:
        return {"items": rows, "next_after": None, "next_before": rows[0]["sequence"] if len(rows) == limit else None}
    return {"items": rows, "next_after": rows[-1]["sequence"] if len(rows) == limit else None}


@router.get("/{identifier}/documents", response_model=QuerySelection, response_model_exclude_unset=True)
async def selection(request: Request, owner: Owner, identifier: str, for_query: bool = False):
    identifier = _identifier(identifier)
    state = request.app.state
    if for_query:
        if getattr(state, "session_queries", None) is None:
            raise not_found()
        from app.sessions.query import scope_revision

        snapshot = await state.session_selections.snapshot(owner, identifier)
        return {
            "document_ids": [row.id for row in snapshot],
            "revision": scope_revision(snapshot),
            "generation_available": state.session_generation_enabled and state.session_query_provider_factory is not None,
        }
    ids = await state.session_selections.get(owner, identifier)
    return {"document_ids": list(ids)}


@router.put("/{identifier}/documents", response_model=Selection)
async def replace_selection(request: Request, owner: Owner, identifier: str, data: Selection):
    if len(set(data.document_ids)) != len(data.document_ids):
        raise error(422, "duplicate_document", "Select each document at most once.")
    ids = await request.app.state.session_selections.replace(owner, _identifier(identifier), data.document_ids)
    return {"document_ids": list(ids)}
