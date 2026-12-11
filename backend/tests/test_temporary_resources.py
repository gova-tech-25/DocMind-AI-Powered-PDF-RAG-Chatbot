"""Resource integration against isolated real SQLite, with synthetic content."""

import asyncio
import sqlite3

from fastapi import HTTPException
import pytest

from app.ownership import OwnerType, _issue_owner
from app.sessions.journal import CleanupJournal
from app.sessions.repository import SessionStoreUnavailable
from app.sessions.resources import (ConversationRepository, DocumentRepository,
                                    MessageRepository, ResourceConflict, SelectionRepository)
from test_anonymous_sessions import store


async def owner(service):
    created = await service.create()
    return created, _issue_owner(OwnerType.SESSION, created.session.owner_id,
                                 created.session.expires_at)


async def test_schema_restart_and_owner_scoped_pages(store):
    service, repo, clock = store
    first, a = await owner(service)
    _, b = await owner(service)
    documents = DocumentRepository(repo, clock)
    chats = ConversationRepository(repo, clock)
    rows = [await documents.create(a, filename="same.pdf", file_size=3) for _ in range(3)]
    await documents.create(b, filename="same.pdf", file_size=3)
    chat_rows = [await chats.create(a, title="Topic") for _ in range(3)]
    await chats.create(b, title="Topic")
    await repo.close()
    await repo.initialize()
    await repo.initialize()
    assert await service.lookup_active(first.credential)
    for repository, expected in ((documents, rows), (chats, chat_rows)):
        page = await repository.list_page(a, limit=2)
        tail = await repository.list_page(a, after=page[-1]["id"], limit=2)
        assert [item["id"] for item in page + tail] == sorted(item["id"] for item in expected)
        with pytest.raises(HTTPException) as error:
            await repository.get(b, page[0]["id"])
        assert error.value.status_code == 404
    assert all(row["storage_ref"] == row["id"] for row in rows)
    assert await repo._transaction(lambda db: db.execute("PRAGMA user_version").fetchone()[0]) == 4
    assert await repo._transaction(lambda db: db.execute("PRAGMA foreign_keys").fetchone()[0]) == 1


async def test_v2_upgrade_preserves_active_and_revoked_sessions(store):
    service, repo, clock = store
    active, _ = await owner(service)
    terminal, _ = await owner(service)
    await service.revoke(terminal.credential)
    await repo.close()
    with sqlite3.connect(repo.path) as db:
        for table in ("temporary_selections", "temporary_messages",
                      "temporary_documents", "temporary_conversations"):
            db.execute(f"DROP TABLE {table}")
        db.execute("PRAGMA user_version=2")
    await repo.initialize()
    assert (await service.lookup_active(active.credential)).owner_id == active.session.owner_id
    assert await service.lookup_active(terminal.credential) is None
    claim = await CleanupJournal(repo, clock).claim()
    assert claim.owner_id == terminal.session.owner_id


async def test_document_transitions_selection_replacement_and_deletion(store):
    service, repo, clock = store
    _, a = await owner(service)
    _, b = await owner(service)
    docs = DocumentRepository(repo, clock)
    chats = ConversationRepository(repo, clock)
    selections = SelectionRepository(repo, clock)
    chat = (await chats.create(a, title="Topic"))["id"]
    document = (await docs.create(a, filename="display.pdf", file_size=42))["id"]
    foreign = (await docs.create(b, filename="foreign.pdf", file_size=42))["id"]
    with pytest.raises(ResourceConflict):
        await docs.transition(a, document, "ready", page_count=1, chunk_count=1)
    assert await selections.replace(a, chat, [document]) == (document,)
    with pytest.raises(HTTPException):
        await selections.get(a, chat, for_retrieval=True)
    for invalid in ([foreign], [document, "missing"]):
        with pytest.raises(HTTPException):
            await selections.replace(a, chat, invalid)
    with pytest.raises(ValueError):
        await selections.replace(a, chat, [document, document])
    assert await selections.get(a, chat) == (document,)
    await docs.transition(a, document, "processing")
    updated = await docs.transition(a, document, "ready", page_count=2, chunk_count=3, index_version="v1")
    assert (updated["page_count"], updated["chunk_count"], updated["index_version"]) == (2, 3, "v1")
    assert await selections.get(a, chat, for_retrieval=True) == (document,)
    with pytest.raises(HTTPException):
        await docs.request_deletion(b, document)
    deleted = await docs.request_deletion(a, document)
    assert deleted == await docs.request_deletion(a, document)
    assert deleted["storage_ref"] == document and deleted["index_version"] == "v1"
    assert await selections.get(a, chat) == ()
    with pytest.raises(HTTPException):
        await selections.replace(a, chat, [document])
    assert await selections.replace(a, chat, []) == ()
    with pytest.raises(HTTPException):
        await selections.get(a, chat, for_retrieval=True)


async def test_atomic_turn_replay_pagination_and_parent_deletion(store):
    service, repo, clock = store
    _, a = await owner(service)
    _, b = await owner(service)
    chats = ConversationRepository(repo, clock)
    messages = MessageRepository(repo, clock)
    chat = (await chats.create(a, title="First"))["id"]
    assert (await chats.rename(a, chat, "New"))["title"] == "New"
    turn = dict(question="Question", answer="Answer", citations=[{"file": "display.pdf", "page": 2}])
    first = await messages.save_turn(a, chat, "turn_1", **turn)
    assert first[1]["citations"][0]["page"] == 2
    assert await messages.save_turn(a, chat, "turn_1", **turn) == first
    with pytest.raises(ResourceConflict):
        await messages.save_turn(a, chat, "turn_1", question="Different", answer="Answer")
    with pytest.raises(HTTPException):
        await messages.save_turn(b, chat, "turn_2", **turn)
    with pytest.raises(ValueError):
        await messages.list_page(a, chat, limit=101)
    await repo.close()
    await repo.initialize()
    page = await messages.list_page(a, chat, limit=1)
    assert page == first[:1]
    assert await messages.list_page(a, chat, after=page[0]["sequence"]) == first[1:]
    assert not await chats.delete(b, chat)
    assert await chats.delete(a, chat)
    assert not await chats.delete(a, chat)
    assert await repo._transaction(lambda db: db.execute("SELECT COUNT(*) FROM temporary_messages").fetchone()[0]) == 0


async def test_database_rejects_foreign_parent_links_and_rolls_back_turn(store):
    service, repo, clock = store
    _, a = await owner(service)
    _, b = await owner(service)
    chat = (await ConversationRepository(repo, clock).create(a, title="Topic"))["id"]
    document = (await DocumentRepository(repo, clock).create(b, filename="display.pdf", file_size=3))["id"]
    with pytest.raises(SessionStoreUnavailable):
        await repo._transaction(lambda db: db.execute(
            "INSERT INTO temporary_selections VALUES (?,?,?,0)", (a.owner_id, chat, document)))
    with pytest.raises(SessionStoreUnavailable):
        await repo._transaction(lambda db: db.execute("""INSERT INTO temporary_messages
            (id,owner_id,conversation_id,role,content,citations,request_id,created_at)
            VALUES ('msg_test',?,?,'user','synthetic','[]','turn_test',0)""", (b.owner_id, chat)))
    await repo._transaction(lambda db: db.execute("""CREATE TRIGGER reject_answer BEFORE INSERT
        ON temporary_messages WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'synthetic'); END"""))
    messages = MessageRepository(repo, clock)
    with pytest.raises(SessionStoreUnavailable):
        await messages.save_turn(a, chat, "turn", question="Question", answer="Answer")
    assert await messages.list_page(a, chat) == []


@pytest.mark.parametrize("terminal", ["expiry", "revocation"])
async def test_terminal_session_and_unresolved_cleanup(store, terminal):
    service, repo, clock = store
    created, context = await owner(service)
    docs = DocumentRepository(repo, clock)
    await docs.create(context, filename="display.pdf", file_size=3)
    if terminal == "expiry":
        clock.advance(3600)
    else:
        await service.revoke(created.credential)
    with pytest.raises(HTTPException):
        await docs.create(context, filename="too-late.pdf", file_size=3)
    journal = CleanupJournal(repo, clock)
    claim = await journal.claim()
    assert claim is not None and not await journal.complete(claim, no_stores=True)
    assert not await journal.complete(claim)
    assert await journal.current(claim)


async def test_lock_contention_fails_closed_and_parameterized_text_survives(store):
    service, repo, clock = store
    _, a = await owner(service)
    chats = ConversationRepository(repo, clock)
    repo.busy_timeout_ms = 10
    with sqlite3.connect(repo.path, isolation_level=None) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(SessionStoreUnavailable):
            await chats.create(a, title="Blocked")
        blocker.rollback()
    title = "Title ' ; SELECT 1"
    assert (await chats.create(a, title=title))["title"] == title
    assert len(await chats.list_page(a)) == 1


async def test_concurrent_replay_persists_one_pair(store):
    service, repo, clock = store
    _, a = await owner(service)
    conversation = (await ConversationRepository(repo, clock).create(a, title="Topic"))["id"]
    messages = MessageRepository(repo, clock)
    async def save():
        return await messages.save_turn(a, conversation, "turn", question="Question", answer="Answer")
    first, second = await asyncio.gather(save(), save())
    assert first == second == await messages.list_page(a, conversation)
