import asyncio
import json
import logging
import os
import re
from time import monotonic

from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.messages import AIMessage
import uvicorn
from app.main import app
from app.services import llm_service, rag_service
from app.sessions.vector_index import DIMENSIONS
from gate_observation import ObserveASGI, install, outcome, seed_stripes

if os.getenv("DOCMIND_TEST_EMBEDDINGS") == "deterministic":
    rag_service._embeddings_instance = DeterministicFakeEmbedding(size=DIMENSIONS)

class Provider:
    async def ainvoke(self, prompt):
        text = prompt.to_messages()[1].content
        if text.startswith("Conversation (JSON):"):
            return AIMessage(content="What do the vacation and remote work policies say?")
        question = json.loads(text.rsplit("\nQuestion (JSON): ", 1)[1])
        if "fixture-abstain-" in question:
            return AIMessage(content=json.dumps({"status": "insufficient_evidence", "excerpts": []}))
        evidence = re.search(r"^Source ID: (S\d+)\nDocument: [^\n]+\nPage: \d+\nContent: (.+)$", text, re.MULTILINE)
        assert evidence
        source_id = "S99" if "fixture-fabricated-" in question else evidence[1]
        return AIMessage(content=json.dumps({"status": "answered", "excerpts": [
            {"source_id": source_id, "quote": json.loads(evidence[2])}]}))

    async def astream(self, prompt):
        started = monotonic()
        question = prompt.to_messages()[1].content
        marker = re.search(r"fixture-(fail|hold)-([a-f0-9-]{36})", question)
        row = None
        if marker:
            behavior, key = marker.groups()
            row = observed.setdefault(key, {"opened": 0, "closed": 0, "release": asyncio.Event()})
            row["opened"] += 1
        try:
            if marker and behavior == "fail":
                raise ValueError("deterministic synthetic provider failure")
            answer = (await self.ainvoke(prompt)).content
            yield answer[:25]
            if marker:
                await asyncio.wait_for(row["release"].wait(), timeout=22)
            yield answer[25:]
        finally:
            if row is not None:
                row["closed"] += 1
                row["provider_lifetime_ms"] = round((monotonic() - started)*1000, 2)


observed = {}

llm_service.get_llm = lambda *_args, **_kwargs: Provider()
logging.getLogger("websockets.server").setLevel(logging.DEBUG)

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from fastapi import Request, HTTPException
import hmac

now = datetime(2030, 1, 1, tzinfo=timezone.utc)
original = app.router.lifespan_context

@asynccontextmanager
async def fixture_lifespan(application):
    async with original(application):
        application.state.anonymous_sessions.clock = lambda: now
        def documents(db):
            return [row[0] for row in db.execute("SELECT id FROM temporary_documents")]
        seed_stripes(await application.state.anonymous_session_repository._transaction(documents))
        yield

app.router.lifespan_context = fixture_lifespan

@app.post("/api/v1/verification/clock", include_in_schema=False)
async def advance(request: Request):
    global now
    if not hmac.compare_digest(request.headers.get("X-Test-Control", ""), os.environ["R34_CONTROL"]):
        raise HTTPException(403)
    seconds = (await request.json()).get("seconds")
    if type(seconds) is not int or seconds not in (1, 9):
        raise HTTPException(400)
    now += timedelta(seconds=seconds)
    return {"advanced": True}

if os.getenv("ANONYMOUS_GENERATION_ENABLED", "false").lower() == "true":
    app.state.session_query_provider_factory = Provider



@app.post("/api/v1/verification/cleanup", include_in_schema=False)
async def verification_cleanup(request: Request):
    global now
    if not hmac.compare_digest(request.headers.get("X-Test-Control", ""), os.environ["R34_CONTROL"]):
        raise HTTPException(403)
    body = await request.json()
    seconds = body.get("seconds", 0)
    if type(seconds) is not int or seconds not in (0, 1, 9, 10):
        raise HTTPException(400)
    now += timedelta(seconds=seconds)
    lifecycle = app.state.session_lifecycle
    if body.get("sweep") is True:
        await lifecycle.sweep()
    def count(db):
        return {table: db.execute(f"SELECT COUNT(*) FROM temporary_{table}").fetchone()[0]
                for table in ("documents", "conversations", "messages", "selections")}
    result = await app.state.anonymous_session_repository._transaction(count)
    pdfs = app.state.session_pdfs
    result["files"] = await pdfs._io(lambda: sum(p.is_file() for p in pdfs.root.glob("*/*")))
    index = app.state.session_index
    result["collections"] = await pdfs._io(lambda: len(index._client.list_collections()))
    result["jobs"] = await lifecycle.journal.diagnostics()
    return result


from app import main as implementation
original_service = implementation.AnonymousSessionService
implementation.AnonymousSessionService = lambda *args, **kwargs: original_service(*args, clock=lambda: now, **kwargs)

@app.post("/api/v1/verification/sse-state", include_in_schema=False)
async def verification_sse(request: Request):
    if not hmac.compare_digest(request.headers.get("X-Test-Control", ""), os.environ["R34_CONTROL"]):
        raise HTTPException(403)
    body = await request.json()
    key = body["key"]
    conversation = body["conversation"]
    if not re.fullmatch(r"[a-f0-9-]{36}", key) or not re.fullmatch(r"chat_[a-f0-9]{32}", conversation):
        raise HTTPException(400)
    if body.get("expire") is True:
        from app.sessions.repository import timestamp
        current = timestamp(lambda: now)
        def expire(db):
            return db.execute("""UPDATE anonymous_sessions SET created_at=MIN(created_at, ?),
                last_activity_at=?, expires_at=? WHERE owner_id=(
                    SELECT owner_id FROM temporary_conversations WHERE id=?
                ) AND revoked_at IS NULL AND expired_at IS NULL""",
                (current - 2, current - 1, current, conversation)).rowcount
        assert await app.state.anonymous_session_repository._transaction(expire) == 1
    row = observed.get(key, {})
    if body.get("release") is True:
        row["release"].set()
    def count(db):
        return db.execute("""SELECT COUNT(*) FROM temporary_messages
                            WHERE conversation_id=? AND request_id=?""", (conversation, key)).fetchone()[0]
    return {"opened": row.get("opened", 0), "closed": row.get("closed", 0),
            "stored": await app.state.anonymous_session_repository._transaction(count),
            "provider_lifetime_ms": row.get("provider_lifetime_ms", 0),
            **outcome(key)}

if __name__ == "__main__":
    install()
    uvicorn.run(ObserveASGI(app), host="0.0.0.0", port=8000, log_level="debug", timeout_graceful_shutdown=12)
