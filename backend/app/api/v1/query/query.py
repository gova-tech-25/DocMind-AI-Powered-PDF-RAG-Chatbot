"""Query API endpoints for RAG."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, contextmanager, suppress
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from anyio import CancelScope, create_task_group
from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pymongo.errors import PyMongoError

from app.config import get_settings
from app.core.security import get_current_user, security
from app.models import ChatSession, Message, User
from app.schemas.chat import ChatSessionCreate, SourceCitationResponse
from app.schemas.query import QueryRequest, QueryResponse, StreamEvent, WebSocketTicketRequest, WebSocketTicketResponse
from app.services import llm_service, rag_service, websocket_tickets
from app.services.auth_service import decode_token
from app.services.chat_service import TurnConflict, chat_service
from app.services.document_service import document_service
from app.services.provider_config import ProviderUnavailable
from app.utils.logging import get_logger

logger = get_logger(__name__)
router = APIRouter()
_NO_DOCUMENTS = "No documents have been processed. Please upload PDFs first."
_ACTIVE_REQUESTS: set[tuple[str, str, UUID]] = set()
_CHAT_ID = re.compile(r"[0-9a-fA-F]{24}")
_WS_DENIAL = "WebSocket authorization failed"


class _WebSocketAuthorizationLost(Exception):
    """The connection no longer has a valid account and session."""


@dataclass
class StreamProgress:
    committing: bool = False


@contextmanager
def _claim_request(query: QueryRequest, user: User, *, save: bool):
    if not save or query.request_id is None:
        yield
        return
    if not query.chat_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A request ID requires an existing chat.")
    key = (str(user.id), query.chat_id.lower(), query.request_id)
    if key in _ACTIVE_REQUESTS:
        raise HTTPException(status.HTTP_409_CONFLICT, "This request is already generating.")
    _ACTIVE_REQUESTS.add(key)
    try:
        yield
    finally:
        _ACTIVE_REQUESTS.discard(key)


async def _find_chat(query: QueryRequest, user: User, *, save: bool) -> ChatSession | None:
    if not save or not query.chat_id:
        return None
    chat = await chat_service.get_chat(query.chat_id, user)
    if chat is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat session not found")
    return chat


async def _prepare_query(query: QueryRequest, user: User, chat: ChatSession | None):
    user_id = str(user.id)
    ready = await document_service.get_ready_documents_for_retrieval(user_id)
    collection = rag_service.get_user_collection(user_id) if ready else None
    if collection is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _NO_DOCUMENTS)

    settings = get_settings()
    provider = query.llm_provider or (chat.llm_provider if chat else settings.llm_provider)
    history = await chat_service.get_recent_messages(chat, limit=10, exclude_request_id=query.request_id) if chat else []
    prepared = await llm_service.prepare_answer(
        query.question, history, provider, collection, ready, query.retrieval_k or settings.retrieval_k,
    )
    return provider, prepared


def _saved_response(message: Message) -> QueryResponse:
    return QueryResponse(
        answer=message.content,
        sources=[SourceCitationResponse.model_validate(source) for source in message.sources],
        chat_id=message.chat_id,
        model_used=message.model_used,
        message_id=str(message.id),
    )


async def _persist(query: QueryRequest, user: User, chat: ChatSession | None, answer: llm_service.GroundedAnswer,
                   provider: str) -> QueryResponse:
    if chat is None:
        title = query.question[:50] + "..." if len(query.question) > 50 else query.question
        chat = await chat_service.create_chat(user, ChatSessionCreate(title=title, llm_provider=provider))
    message = await chat_service.save_turn(chat, query.question, answer.text, answer.sources, provider, query.request_id)
    return _saved_response(message)


def _fail_query(exc: Exception) -> HTTPException:
    if isinstance(exc, TurnConflict):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, rag_service.EvidenceUnavailable):
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))
    logger.warning("Query database operation failed ({})", type(exc).__name__)
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Document or chat data is temporarily unavailable.")


async def _answer_query(query: QueryRequest, user: User, *, save: bool) -> QueryResponse:
    try:
        with _claim_request(query, user, save=save):
            chat = await _find_chat(query, user, save=save)
            if chat is not None and query.request_id is not None:
                saved = await chat_service.find_turn(chat, query.request_id, query.question)
                if saved is not None:
                    return _saved_response(saved)

            provider, prepared = await _prepare_query(query, user, chat)
            answer = await llm_service.complete_answer(prepared)
            if save:
                return await _persist(query, user, chat, answer, provider)
            return QueryResponse(
                answer=answer.text,
                sources=[SourceCitationResponse.model_validate(source) for source in answer.sources],
                model_used=provider,
            )
    except (rag_service.EvidenceUnavailable, PyMongoError, TurnConflict) as exc:
        raise _fail_query(exc) from None


@router.post("/", response_model=QueryResponse)
async def query_rag(query_request: QueryRequest, current_user: User = Depends(get_current_user)) -> QueryResponse:
    return await _answer_query(query_request, current_user, save=True)


@router.post("/q", response_model=QueryResponse)
async def quick_query(query_request: QueryRequest, current_user: User = Depends(get_current_user)) -> QueryResponse:
    return await _answer_query(query_request, current_user, save=False)


async def _generate_stream_response(
    query: QueryRequest,
    user: User,
    progress: StreamProgress,
    *,
    authorize_commit: Callable[[], Awaitable[User]] | None = None,
) -> AsyncIterator[StreamEvent]:
    request_id = query.request_id
    try:
        with _claim_request(query, user, save=True):
            chat = await _find_chat(query, user, save=True)
            if chat is not None and request_id is not None:
                saved = await chat_service.find_turn(chat, request_id, query.question)
                if saved is not None:
                    yield StreamEvent(type="start", request_id=request_id, mode="replay")
                    yield StreamEvent(type="complete", request_id=request_id, result=_saved_response(saved))
                    return

            provider, prepared = await _prepare_query(query, user, chat)
            mode = llm_service.streaming_mode(prepared)
            yield StreamEvent(type="start", request_id=request_id, mode=mode)

            deltas = []
            async with aclosing(llm_service.stream_answer_text(prepared, native=mode == "native")) as stream:
                async for text in stream:
                    deltas.append(text)
                    yield StreamEvent(type="delta", request_id=request_id, content=text)

            text = "".join(deltas).strip()
            if prepared.evidence and not text:
                raise ProviderUnavailable("The selected LLM provider returned no text.")
            answer = llm_service.validate_answer(text, prepared.evidence)
            # Cancellation before this checkpoint discards the provisional text. Once a
            # validated turn starts committing, let the finite database operation finish.
            await asyncio.sleep(0)
            if authorize_commit is not None:
                await authorize_commit()
            progress.committing = True
            with CancelScope(shield=True):
                result = await _persist(query, user, chat, answer, provider)
            yield StreamEvent(type="complete", request_id=request_id, result=result)
    except (HTTPException, ProviderUnavailable, rag_service.EvidenceUnavailable, PyMongoError, TurnConflict) as exc:
        if isinstance(exc, HTTPException):
            content = str(exc.detail)
        elif isinstance(exc, ProviderUnavailable):
            content = str(exc)
        else:
            content = str(_fail_query(exc).detail)
        yield StreamEvent(type="error", request_id=request_id, content=content)


class QueryStreamingResponse(StreamingResponse):
    """Monitor disconnects even when the provider has no new delta to send."""

    async def __call__(self, scope, receive, send) -> None:
        async with create_task_group() as tasks:
            async def watch_disconnect():
                await self.listen_for_disconnect(receive)
                tasks.cancel_scope.cancel()

            tasks.start_soon(watch_disconnect)
            try:
                await self.stream_response(send)
            except OSError:
                pass
            finally:
                tasks.cancel_scope.cancel()
                with CancelScope(shield=True):
                    await self.body_iterator.aclose()


@router.post("/stream")
async def query_stream(query_request: QueryRequest, current_user: User = Depends(get_current_user)) -> StreamingResponse:
    async def generate():
        async with aclosing(_generate_stream_response(query_request, current_user, StreamProgress())) as events:
            async for event in events:
                yield f"data: {event.model_dump_json(exclude_none=True)}\n\n"

    return QueryStreamingResponse(generate(), media_type="text/event-stream",
                                  headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/ws/ticket", response_model=WebSocketTicketResponse, status_code=status.HTTP_201_CREATED)
async def create_websocket_ticket(
    ticket_request: WebSocketTicketRequest,
    request: Request,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> WebSocketTicketResponse:
    try:
        user = await asyncio.wait_for(get_current_user(credentials), websocket_tickets.STORE_TIMEOUT)
        if not get_settings().ws_allowed_origins:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "WebSocket queries are unavailable.")
        client_host = request.client.host if request.client else None
        if not websocket_tickets.transport_allowed(request.url.scheme, request.url.hostname, client_host):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "WebSocket tickets require HTTPS.")
        chat_id = ticket_request.chat_id.lower()
        try:
            claims = decode_token(credentials.credentials) if credentials else {}
        except ValueError:
            claims = {}
        grant = websocket_tickets.grant_from_access_claims(claims, str(user.id), chat_id)
        if grant is None or not await websocket_tickets.session_active(grant):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "A current authentication session is required.")
        if _CHAT_ID.fullmatch(chat_id) is None or await asyncio.wait_for(
            chat_service.get_chat(chat_id, user), websocket_tickets.STORE_TIMEOUT,
        ) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat session not found")
        ticket, expires_at = await websocket_tickets.issue_ticket(grant)
    except websocket_tickets.TicketRateLimit:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "WebSocket ticket limit reached.",
                            headers={"Retry-After": "60", "Cache-Control": "no-store"}) from None
    except websocket_tickets.STORE_ERRORS:
        logger.warning("WebSocket ticket store unavailable")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "WebSocket tickets are temporarily unavailable.") from None
    response.headers["Cache-Control"] = "no-store"
    return WebSocketTicketResponse(ticket=ticket, expires_at=expires_at)


async def _authorize_websocket(websocket: WebSocket) -> websocket_tickets.TicketGrant | None:
    origins = websocket.headers.getlist("origin")
    query = list(websocket.query_params.multi_items())
    client_host = websocket.client.host if websocket.client else None
    if (len(origins) != 1 or origins[0] not in get_settings().ws_allowed_origins
            or not websocket_tickets.transport_allowed(websocket.url.scheme, websocket.url.hostname, client_host)
            or len(query) != 1 or query[0][0] != "chat_id" or _CHAT_ID.fullmatch(query[0][1]) is None):
        return None
    origin = urlsplit(origins[0])
    if not websocket_tickets.transport_allowed(origin.scheme, origin.hostname, client_host):
        return None
    ticket = websocket_tickets.ticket_from_protocols(websocket.scope.get("subprotocols", []))
    if ticket is None:
        return None
    try:
        grant = await websocket_tickets.consume_ticket(ticket, query[0][1].lower())
        if grant is None:
            return None
        user = await websocket_tickets.authorized_user(grant)
        if user is None or await asyncio.wait_for(
            chat_service.get_chat(grant.chat_id, user), websocket_tickets.STORE_TIMEOUT,
        ) is None:
            return None
        return grant
    except websocket_tickets.STORE_ERRORS:
        logger.warning("WebSocket authorization store unavailable")
        return None


async def _send_websocket_turn(websocket, query, user, progress, authorization, require_user):
    async with aclosing(_generate_stream_response(query, user, progress, authorize_commit=require_user)) as events:
        async for event in events:
            if authorization.done():
                return
            if event.type == "complete":
                await require_user()
            await websocket.send_text(event.model_dump_json(exclude_none=True))


@router.websocket("/ws/query")
async def websocket_query(websocket: WebSocket) -> None:
    grant = await _authorize_websocket(websocket)
    if grant is None:
        await websocket.close(code=1008, reason=_WS_DENIAL)
        return

    await websocket.accept(subprotocol=websocket_tickets.QUERY_PROTOCOL)
    authorization = asyncio.create_task(websocket_tickets.wait_until_unauthorized(grant))

    async def require_user() -> User:
        if authorization.done():
            raise _WebSocketAuthorizationLost
        try:
            user = await websocket_tickets.authorized_user(grant)
        except websocket_tickets.STORE_ERRORS:
            raise _WebSocketAuthorizationLost from None
        if user is None or authorization.done():
            raise _WebSocketAuthorizationLost
        return user

    incoming = asyncio.create_task(websocket.receive_text())
    generation = None
    progress = StreamProgress()
    try:
        while True:
            finished, _ = await asyncio.wait({incoming, authorization}, return_when=asyncio.FIRST_COMPLETED)
            if authorization in finished:
                await websocket.close(code=1008, reason=_WS_DENIAL)
                return
            raw = incoming.result()
            try:
                query = QueryRequest.model_validate_json(raw)
                if query.chat_id is not None and query.chat_id.lower() != grant.chat_id:
                    raise ValueError("Chat mismatch")
                query.chat_id = grant.chat_id
            except ValueError:
                await websocket.send_text(StreamEvent(type="error", content="Invalid query.").model_dump_json(exclude_none=True))
                incoming = asyncio.create_task(websocket.receive_text())
                continue
            user = await require_user()
            progress = StreamProgress()
            generation = asyncio.create_task(
                _send_websocket_turn(websocket, query, user, progress, authorization, require_user),
            )
            incoming = asyncio.create_task(websocket.receive_text())
            while True:
                finished, _ = await asyncio.wait({generation, incoming, authorization}, return_when=asyncio.FIRST_COMPLETED)
                if authorization in finished:
                    if not progress.committing:
                        generation.cancel()
                    await websocket.close(code=1008, reason=_WS_DENIAL)
                    return
                if generation in finished:
                    await generation
                    break

                command = incoming.result()
                incoming = asyncio.create_task(websocket.receive_text())
                try:
                    control = json.loads(command)
                except ValueError:
                    continue
                expected = str(query.request_id) if query.request_id else None
                if not (isinstance(control, dict) and control.get("type") == "cancel"
                        and control.get("request_id") == expected and not progress.committing):
                    continue
                generation.cancel()
                await asyncio.gather(generation, return_exceptions=True)
                await websocket.send_text(StreamEvent(
                    type="cancelled", request_id=query.request_id,
                ).model_dump_json(exclude_none=True))
                break
    except _WebSocketAuthorizationLost:
        with suppress(WebSocketDisconnect):
            await websocket.close(code=1008, reason=_WS_DENIAL)
    except WebSocketDisconnect:
        pass
    finally:
        authorization.cancel()
        incoming.cancel()
        if generation is not None and not progress.committing:
            generation.cancel()
        # Finish joining the socket's tasks even if the caller cancels its scope.
        with CancelScope(shield=True):
            await asyncio.gather(*(task for task in (authorization, incoming, generation) if task is not None),
                                 return_exceptions=True)
