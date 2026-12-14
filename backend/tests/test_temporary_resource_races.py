"""Exercise real v3 repository mutations against competing session transactions."""

import asyncio
from threading import Event

from fastapi import HTTPException
import pytest

from app.sessions.journal import CleanupJournal
from app.sessions.repository import SessionRepository
from app.sessions.resources import (ConversationRepository, DocumentRepository,
                                    MessageRepository, SelectionRepository)
from app.sessions.service import AnonymousSessionService
from test_anonymous_sessions import store
from test_temporary_resources import owner


TABLES = ("temporary_documents", "temporary_conversations", "temporary_messages",
          "temporary_selections")


async def snapshot(repo):
    def inspect(db):
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        return {table: sorted(tuple(row) for row in db.execute(f"SELECT * FROM {table}"))
                for table in TABLES}
    return await repo._transaction(inspect)


async def overlap(monkeypatch, first_repo, first, second_repo, second):
    """Hold the first real SQLite writer after its callback, before commit."""
    holding, release, competing = Event(), Event(), Event()
    first_transaction = first_repo._transaction
    second_connect = second_repo._connect

    async def held(operation, **options):
        def wrapped(db):
            result = operation(db)
            holding.set()
            assert release.wait(5), "test failed to release the first SQLite writer"
            return result
        return await first_transaction(wrapped, **options)

    def observed_connect():
        connection = second_connect()
        competing.set()
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(first_repo, "_transaction", held)
        patch.setattr(second_repo, "_connect", observed_connect)
        tasks = [asyncio.create_task(first())]
        try:
            assert await asyncio.to_thread(holding.wait, 5)
            tasks.append(asyncio.create_task(second()))
            assert await asyncio.to_thread(competing.wait, 5)
            assert not tasks[1].done()
        finally:
            release.set()
            results = await asyncio.gather(*tasks, return_exceptions=True)
    return results


@pytest.fixture
def race_store(store, event_loop):
    service, repo, clock = store
    other = SessionRepository(repo.path, busy_timeout_ms=5000)
    event_loop.run_until_complete(other.initialize())
    try:
        yield service, repo, clock, other, AnonymousSessionService(other, clock=clock)
    finally:
        event_loop.run_until_complete(other.close())


@pytest.mark.parametrize("mutation", ["create", "document", "conversation", "turn", "selection", "delete"])
@pytest.mark.parametrize("revoke_first", [False, True], ids=["write-first", "revoke-first"])
async def test_revocation_serializes_real_resource_mutations(race_store, monkeypatch, mutation, revoke_first):
    service, repo, clock, other, revoker = race_store
    created, context = await owner(service)
    _, foreign = await owner(service)
    docs, chats = DocumentRepository(repo, clock), ConversationRepository(repo, clock)
    messages, selections = MessageRepository(repo, clock), SelectionRepository(repo, clock)
    document = (await docs.create(context, filename="initial.pdf", file_size=1))["id"]
    replacement = (await docs.create(context, filename="replacement.pdf", file_size=1))["id"]
    await docs.create(foreign, filename="foreign.pdf", file_size=1)
    chat = (await chats.create(context, title="Initial"))["id"]
    await selections.replace(context, chat, [document])
    await messages.save_turn(context, chat, "initial", question="Q", answer="A")
    before = await snapshot(repo)
    clock.advance(1)
    operations = {
        "create": lambda: docs.create(context, filename="new.pdf", file_size=1),
        "document": lambda: docs.transition(context, document, "processing"),
        "conversation": lambda: chats.rename(context, chat, "Updated"),
        "turn": lambda: messages.save_turn(context, chat, "second", question="Q2", answer="A2"),
        "selection": lambda: selections.replace(context, chat, [replacement, document]),
        "delete": lambda: chats.delete(context, chat),
    }

    async def revoke():
        return await revoker.revoke(created.credential)

    if revoke_first:
        revoked, result = await overlap(monkeypatch, other, revoke, repo, operations[mutation])
    else:
        result, revoked = await overlap(monkeypatch, repo, operations[mutation], other, revoke)
    assert revoked.revoked_at == clock()
    assert revoked.last_activity_at == created.session.last_activity_at
    assert revoked.expires_at == created.session.expires_at
    after = await snapshot(repo)
    if revoke_first:
        assert isinstance(result, HTTPException) and result.status_code == 401
        assert after == before
    else:
        assert not isinstance(result, BaseException)
        if mutation == "create":
            assert [row for row in after[TABLES[0]] if row not in before[TABLES[0]]][0][2] == "new.pdf"
            assert len(after[TABLES[0]]) == len(before[TABLES[0]]) + 1
        elif mutation == "document":
            assert next(row for row in after[TABLES[0]] if row[0] == document)[5] == "processing"
        elif mutation == "conversation":
            assert after[TABLES[1]][0][2] == "Updated"
        elif mutation == "turn":
            assert [row[4:6] for row in after[TABLES[2]][-2:]] == [("user", "Q2"), ("assistant", "A2")]
        elif mutation == "selection":
            assert [row[2] for row in sorted(after[TABLES[3]], key=lambda row: row[3])] == [replacement, document]
        else:
            assert result is True
            assert all(not after[table] for table in TABLES[1:])
        assert [row for row in after[TABLES[0]] if row[1] == foreign.owner_id] == [
            row for row in before[TABLES[0]] if row[1] == foreign.owner_id]
    assert await service.renew_for_activity(created.credential) is None
    journal = CleanupJournal(repo, clock)
    claim = await journal.claim()
    assert claim.owner_id == context.owner_id
    assert not await journal.complete(claim, no_stores=True)
    assert await journal.current(claim)


@pytest.mark.parametrize("renew_first", [False, True], ids=["write-first", "renew-first"])
async def test_renewal_serializes_with_conversation_mutation(race_store, monkeypatch, renew_first):
    service, repo, clock, other, renewer = race_store
    created, context = await owner(service)
    chats = ConversationRepository(repo, clock)
    chat = (await chats.create(context, title="Initial"))["id"]
    clock.advance(3599)

    async def rename():
        return await chats.rename(context, chat, "Updated")

    async def renew():
        return await renewer.renew_for_activity(created.credential)

    if renew_first:
        renewed, result = await overlap(monkeypatch, other, renew, repo, rename)
    else:
        result, renewed = await overlap(monkeypatch, repo, rename, other, renew)
    assert result["title"] == "Updated"
    assert renewed.last_activity_at == clock()
    clock.advance(1)
    assert await chats.get(context, chat) == result
    current = await service.lookup_active(created.credential)
    assert current.last_activity_at == renewed.last_activity_at
    assert current.expires_at == renewed.expires_at
    assert len((await snapshot(repo))[TABLES[1]]) == 1


@pytest.mark.parametrize("during", [False, True], ids=["expired-before-fence", "expires-before-final-check"])
async def test_expiry_rolls_back_real_turn_and_conversation_update(store, monkeypatch, during):
    service, repo, clock = store
    created, context = await owner(service)
    chats, messages = ConversationRepository(repo, clock), MessageRepository(repo, clock)
    chat = (await chats.create(context, title="Initial"))["id"]
    before = await snapshot(repo)
    clock.advance(3599 if during else 3600)

    if during:
        fence = repo.fenced_write
        async def advance_after_sql(verified, read_clock, mutation, **options):
            def wrapped(db, key):
                result = mutation(db, key)
                assert len(result) == 2
                clock.advance(1)
                return result
            return await fence(verified, read_clock, wrapped, **options)
        with monkeypatch.context() as patch:
            patch.setattr(repo, "fenced_write", advance_after_sql)
            with pytest.raises(HTTPException) as error:
                await messages.save_turn(context, chat, "late", question="Q", answer="A")
    else:
        with pytest.raises(HTTPException) as error:
            await messages.save_turn(context, chat, "late", question="Q", answer="A")
    assert error.value.status_code == 401
    for operation in (lambda: chats.create(context, title="Late"),
                      lambda: chats.rename(context, chat, "Late")):
        with pytest.raises(HTTPException) as rejected:
            await operation()
        assert rejected.value.status_code == 401
    assert await snapshot(repo) == before
    assert await service.renew_for_activity(created.credential) is None
    terminal = await repo.lookup_owner(context.owner_id, clock)
    assert terminal.last_activity_at == created.session.last_activity_at
    assert terminal.expired_at == created.session.expires_at
    journal = CleanupJournal(repo, clock)
    claim = await journal.claim()
    assert claim.owner_id == context.owner_id
    assert not await journal.complete(claim, no_stores=True)
