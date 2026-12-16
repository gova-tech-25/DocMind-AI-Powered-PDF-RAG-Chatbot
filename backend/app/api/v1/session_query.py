"""Cookie-authenticated anonymous SSE. Configuration is never taken from the request."""

import asyncio
import json
from contextlib import aclosing
from threading import Event
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.api.v1.session_conversations import ConversationRoute, Owner, _identifier
from app.core.sse import QueryStreamingResponse
from app.ownership import not_found
from app.research.runtime import current_attempt, observed_route
from app.research.session_metrics import SessionQueryMetrics
from app.services.context_budget import MAX_QUESTION_CHARACTERS
from app.sessions.http import QUERY_METRICS_HEADER, error


class QueryRoute(ConversationRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        return observed_route(handler, "query") if "POST" in self.methods else handler


router = APIRouter(prefix="/session/conversations", tags=["anonymous query"], route_class=QueryRoute)


class QueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                               max_length=MAX_QUESTION_CHARACTERS, pattern=r"^[^\x00]+$")]
    request_id: UUID
    mode: Literal["retrieval", "generation"] = "retrieval"
    expected_scope: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")] | None = None


class SessionQueryStream(QueryStreamingResponse):
    def __init__(self, iterator, cancelled, attempt=None, on_terminal=None):
        super().__init__(iterator, media_type="text/event-stream",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self.cancelled = cancelled
        self.attempt = attempt
        self.frame = None
        self.on_terminal = on_terminal

    async def __call__(self, scope, receive, send):
        async def read():
            event = await receive()
            if event["type"] == "http.disconnect":
                self.cancelled.set()
                if self.attempt is not None:
                    self.attempt.terminal("cancelled", "disconnect")
            return event

        async def write(event):
            if self.cancelled.is_set():
                raise OSError("Anonymous query transport closed")
            try:
                await send(event)
            except OSError:
                self.cancelled.set()
                if self.attempt is not None:
                    self.attempt.terminal("failed", "send_failure")
                raise
            if self.attempt is not None and event["type"] == "http.response.body" and self.frame:
                kind, code = self.frame
                self.frame = None
                if kind == "response":
                    self.attempt.first_response()
                elif kind == "complete":
                    self.attempt.terminal("replayed" if self.attempt.replayed else "complete", "complete")
                elif kind in {"error", "cancelled"}:
                    outcome = "cancelled" if kind == "cancelled" else self.attempt.classify(code)
                    self.attempt.terminal(outcome, "complete")

        if self.attempt is None:
            return await super().__call__(scope, read, write)
        with self.attempt.bind():
            try:
                await super().__call__(scope, read, write)
            except asyncio.CancelledError:
                self.attempt.terminal("cancelled")
                raise
            finally:
                # Covers unexpected stream termination before a terminal frame.
                self.attempt.terminal("cancelled" if self.cancelled.is_set() else "failed", "disconnect"
                                      if self.cancelled.is_set() else "send_failure")
                if self.on_terminal is not None:
                    self.on_terminal(self.attempt)
                self.attempt.finish()


@router.post("/{identifier}/query/stream", status_code=200, response_class=SessionQueryStream,
             responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
async def query_stream(request: Request, owner: Owner, identifier: str, data: QueryInput):
    identifier = _identifier(identifier)
    attempt = current_attempt.get()
    if attempt is not None:
        attempt.mode = data.mode
    if data.mode == "generation":
        if not request.app.state.session_generation_enabled:
            raise error(409, "generation_disabled", "Anonymous generation is disabled.")
        if request.app.state.session_query_provider_factory is None:
            raise error(503, "generation_unconfigured", "No local generation provider is configured.")
    cancelled = Event()

    async def generate():
        arguments = {"expected_scope": data.expected_scope} if data.expected_scope is not None else {}
        async with aclosing(request.app.state.session_queries.events(
            request.app, owner, identifier, str(data.request_id), data.question, data.mode, cancelled, **arguments,
        )) as events:
            async for event in events:
                response.frame = (event["type"], event.get("code"))
                yield f"data: {json.dumps(event, ensure_ascii=True, separators=(',', ':'))}\n\n"

    cache = request.app.state.temporary_query_metrics

    def retain(metrics):
        if metrics.replayed or metrics.owner_terminated or metrics.rejection == ("query", "other"):
            return
        try:
            cache.put(owner.owner_id, identifier, str(data.request_id), SessionQueryMetrics.from_attempt(metrics))
        except Exception:
            # A temporary projection cannot change the already finished transport.
            return

    response = SessionQueryStream(generate(), cancelled, attempt, retain)
    return response


@router.get("/{identifier}/query/metrics", response_model=SessionQueryMetrics)
async def query_metrics(request: Request, owner: Owner, identifier: str,
                        request_id: Annotated[UUID, Header(alias=QUERY_METRICS_HEADER)]):
    if len(request.headers.getlist(QUERY_METRICS_HEADER)) != 1:
        raise error(400, "metrics_request", "Invalid query metrics request.")
    identifier = _identifier(identifier)
    await request.app.state.session_conversations.get(owner, identifier)
    result = request.app.state.temporary_query_metrics.get(owner.owner_id, identifier, str(request_id))
    if result is None:
        raise not_found()
    return result
