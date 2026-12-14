"""Cookie-authenticated anonymous SSE. Configuration is never taken from the request."""

import json
from contextlib import aclosing
from threading import Event
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.api.v1.session_conversations import ConversationRoute, Owner, _identifier
from app.core.sse import QueryStreamingResponse
from app.services.context_budget import MAX_QUESTION_CHARACTERS
from app.sessions.http import error


router = APIRouter(prefix="/session/conversations", tags=["anonymous query"],
                   route_class=ConversationRoute)


class QueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1,
                                               max_length=MAX_QUESTION_CHARACTERS, pattern=r"^[^\x00]+$")]
    request_id: UUID
    mode: Literal["retrieval", "generation"] = "retrieval"


class SessionQueryStream(QueryStreamingResponse):
    def __init__(self, iterator, cancelled):
        super().__init__(iterator, media_type="text/event-stream",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self.cancelled = cancelled

    async def __call__(self, scope, receive, send):
        async def read():
            event = await receive()
            if event["type"] == "http.disconnect":
                self.cancelled.set()
            return event

        async def write(event):
            if self.cancelled.is_set():
                raise OSError("Anonymous query transport closed")
            try:
                await send(event)
            except OSError:
                self.cancelled.set()
                raise

        await super().__call__(scope, read, write)


@router.post("/{identifier}/query/stream", status_code=200, response_class=SessionQueryStream,
             responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
async def query_stream(request: Request, owner: Owner, identifier: str, data: QueryInput):
    identifier = _identifier(identifier)
    if data.mode == "generation":
        if not request.app.state.session_generation_enabled:
            raise error(409, "generation_disabled", "Anonymous generation is disabled.")
        if request.app.state.session_query_provider_factory is None:
            raise error(503, "generation_unconfigured", "No local generation provider is configured.")
    cancelled = Event()

    async def generate():
        async with aclosing(request.app.state.session_queries.events(
            request.app, owner, identifier, str(data.request_id), data.question, data.mode, cancelled,
        )) as events:
            async for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=True, separators=(',', ':'))}\n\n"

    return SessionQueryStream(generate(), cancelled)
