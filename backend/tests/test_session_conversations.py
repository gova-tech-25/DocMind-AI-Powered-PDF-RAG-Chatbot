"""Anonymous conversation routes and actual fenced SQLite persistence."""

import re
import sqlite3

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app.sessions.journal import CleanupJournal
from app.sessions.repository import SessionRepository
from app.sessions.resources import MessageRepository, ResourceConflict
from app.sessions.vector_index import IndexUnavailable
from test_anonymous_session_api import ORIGIN, api, create, mutation_headers
from test_session_documents import BASE as PDFs, pdf_api
from test_session_vector_index import UNIT, add, collection, index_api, index_post, owner
from test_temporary_resource_races import overlap


BASE = "/api/v1/session/conversations"
SESSION = "/api/v1/session"
UNKNOWN = "chat_" + "0" * 32


@pytest.fixture
def conversations(monkeypatch, request):
    from app import main

    monkeypatch.setattr(main._settings, "anonymous_conversations_enabled", True)
    monkeypatch.setattr(main._settings, "anonymous_conversations_per_session", 3)
    return request.getfixturevalue("pdf_api")


@pytest.fixture
def indexed_conversations(monkeypatch, request):
    from app import main

    monkeypatch.setattr(main._settings, "anonymous_conversations_enabled", True)
    return request.getfixturevalue("index_api")


def chat(api, session, title=None):
    kwargs = {} if title is None else {"json": {"title": title}}
    response = api.http.post(BASE, headers=mutation_headers(session), **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


def table(api, name):
    with sqlite3.connect(api.repo.path) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return db.execute(f"SELECT * FROM temporary_{name} ORDER BY 1").fetchall()


def test_default_and_invalid_dependency(api, monkeypatch):
    from app import main

    assert len(api.app.openapi()["paths"]) == 5
    assert api.http.get(BASE).status_code == 404
    monkeypatch.setattr(main._settings, "anonymous_conversations_enabled", True)
    with pytest.raises(RuntimeError, match="require private anonymous PDF storage"):
        main.create_application()


@pytest.mark.parametrize("case,status", [
    ("missing", 401), ("expired", 401), ("revoked", 401), ("csrf", 403),
    ("origin", 403), ("bearer", 400),
])
def test_authorization_rejects_before_body_parsing(conversations, case, status):
    api = conversations
    session, _ = create(api)
    headers = mutation_headers(session)
    if case == "missing":
        api.http.cookies.clear()
    elif case == "expired":
        api.clock.advance(3600)
    elif case == "revoked":
        assert api.http.delete(SESSION, headers=headers).status_code == 204
    elif case == "csrf":
        headers.pop("X-DocMind-CSRF")
    elif case == "origin":
        headers["Origin"] = "https://foreign.test"
    elif case == "bearer":
        headers["Authorization"] = "Bearer synthetic-account"
    response = api.http.post(BASE, headers={**headers, "Content-Type": "application/json"}, content="{")
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert not table(api, "conversations")


def test_conversation_contract_pages_quota_and_passive_access(conversations):
    api = conversations
    session, token = create(api)
    headers = mutation_headers(session)
    a, b, c = chat(api, session), chat(api, session, "  Second  "), chat(api, session, "Third")
    assert a["title"] == "New conversation" and b["title"] == "Second"
    assert set(a) == {"id", "title", "created_at", "updated_at"}
    assert all(re.fullmatch(r"chat_[0-9a-f]{32}", item["id"]) for item in (a, b, c))
    identity = api.http.portal.call(owner, api, token)
    assert {row[1] for row in table(api, "conversations")} == {identity.owner_id}
    assert api.http.post(BASE, headers=headers).status_code == 409
    assert api.http.get("/api/v1/chats/").status_code == 404
    assert len(api.app.openapi()["paths"]) == 14
    assert "/api/v1/chats/" not in api.app.openapi()["paths"]

    api.clock.advance(2)
    path = BASE + "/" + b["id"]
    revised = api.http.patch(path, headers=headers, json={"title": "Renamed"})
    assert revised.status_code == 200
    changed = revised.json()
    assert changed["title"] == "Renamed" and changed["created_at"] == b["created_at"]
    assert changed["updated_at"] == b["updated_at"] + 2_000_000
    expected = sorted([a, changed, c], key=lambda item: item["id"])
    first = api.http.get(BASE, params={"limit": 2}).json()
    assert first == {"items": expected[:2], "next_after": expected[1]["id"]}
    assert api.http.get(BASE, params={"limit": 2, "after": first["next_after"]}).json() == {
        "items": expected[2:], "next_after": None}
    assert api.http.get(path).json() == changed
    assert api.http.get(SESSION).json() == session.json()
    assert api.http.get(BASE + "/" + UNKNOWN).status_code == 404
    assert api.http.get(BASE + "/invalid").status_code == 404
    assert api.http.get(BASE, params={"limit": 101}).status_code == 422
    assert api.http.get(BASE, params=[("limit", 1), ("limit", 2)]).status_code == 400
    assert api.http.get(BASE, params={"credential": "marker"}).status_code == 400
    api.clock.advance(3598)
    assert api.http.get(BASE).status_code == 401
    assert api.http.get(path).status_code == 401


@pytest.mark.parametrize("payload", [
    {"title": " "}, {"title": "a" * 256}, {"title": "line\nbreak"}, {"title": 12},
    {"owner_id": "forbidden_value"}, {"provider": "forbidden_value"}, {"system_prompt": "forbidden_value"},
    {"title": "new", "updated_at": 0}, {"api_key": "forbidden_value"},
])
def test_invalid_fields_are_rejected_without_state_change_or_input_echo(conversations, payload):
    api = conversations
    session, _ = create(api)
    original = chat(api, session)
    before = table(api, "conversations")
    for method, path in [("POST", BASE), ("PATCH", BASE + "/" + original["id"])]:
        response = api.http.request(method, path, json=payload, headers=mutation_headers(session))
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "conversation_input"
        assert "forbidden_value" not in response.text
    assert table(api, "conversations") == before


def test_owner_isolation_and_selection_replacement(conversations):
    api = conversations
    alien_session, _ = create(api)
    alien = chat(api, alien_session)
    foreign_document = add(api, alien_session)
    api.http.cookies.clear()
    session, _ = create(api)
    a, b = chat(api, session)["id"], chat(api, session)["id"]
    first, second = add(api, session), add(api, session)
    headers = mutation_headers(session)
    path = BASE + "/" + a
    documents = path + "/documents"
    assert api.http.get(documents).json() == {"document_ids": []}
    assert {item["id"] for item in api.http.get(BASE).json()["items"]} == {a, b}
    for suffix in ("", "/documents", "/messages"):
        assert api.http.get(BASE + "/" + alien["id"] + suffix).status_code == 404
    assert api.http.patch(BASE + "/" + alien["id"], headers=headers, json={"title": "Changed"}).status_code == 404
    assert api.http.delete(BASE + "/" + alien["id"], headers=headers).status_code == 204
    assert any(row[0] == alien["id"] for row in table(api, "conversations"))
    for selected in ([first], [second, first]):
        response = api.http.put(documents, headers=headers, json={"document_ids": selected})
        assert response.status_code == 200 and response.json()["document_ids"] == selected
    before = table(api, "selections")
    for identifiers, status in [
        ([first, first], 422), ([first, "doc_" + "0" * 32], 404),
        ([first, foreign_document], 404), (["invalid"], 422), ([first] * 101, 422),
    ]:
        assert api.http.put(documents, headers=headers, json={"document_ids": identifiers}).status_code == status
        assert table(api, "selections") == before
    assert api.http.get(BASE + "/" + b + "/documents").json() == {"document_ids": []}
    assert api.http.put(documents, headers=headers, json={"document_ids": []}).json() == {"document_ids": []}
    assert not table(api, "selections")


def test_turn_history_citations_conflicts_and_public_write_denial(conversations):
    api = conversations
    session, token = create(api)
    identity = api.http.portal.call(owner, api, token)
    identifier = chat(api, session)["id"]
    path = BASE + "/" + identifier + "/messages"
    messages = api.app.state.session_messages

    async def save(n, answer="Synthetic answer"):
        return await messages.save_turn(identity, identifier, f"turn_{n}", question=f"Question {n}",
                                        answer=answer, citations=[{"file": "/private/synthetic.pdf", "page": 2,
                                                                   "source_id": "/internal/path"}])

    for n in range(3):
        pair = api.http.portal.call(save, n)
        assert [row["role"] for row in pair] == ["user", "assistant"]
    assert api.http.portal.call(save, 0)[0]["id"] == table(api, "messages")[0][1]
    with pytest.raises(ResourceConflict):
        api.http.portal.call(save, 0, "Conflicting answer")
    with pytest.raises(ValueError):
        api.http.portal.call(save, 3, "x" * 65537)
    assert len(table(api, "messages")) == 6

    all_items, after = [], 0
    while after is not None:
        page = api.http.get(path, params={"limit": 2, "after": after})
        assert page.status_code == 200
        all_items.extend(page.json()["items"])
        after = page.json()["next_after"]
    assert [item["id"] for item in all_items] == [row[1] for row in table(api, "messages")]
    assert [item["role"] for item in all_items] == ["user", "assistant"] * 3
    assert len({item["id"] for item in all_items}) == 6
    assert all(item["citations"][0]["file"] == "synthetic.pdf" for item in all_items[1::2])
    assert "internal" not in str(all_items) and "request_id" not in str(all_items)
    assert api.http.get(path, params={"limit": 21}).status_code == 422
    assert api.http.get(path, params={"after": 2**63}).status_code == 422
    assert api.http.post(path, headers=mutation_headers(session), json={"role": "assistant"}).status_code == 405
    assert api.http.delete(BASE + "/" + identifier, headers=mutation_headers(session)).status_code == 204
    assert api.http.delete(BASE + "/" + identifier, headers=mutation_headers(session)).status_code == 204
    assert api.http.get(path).status_code == 404 and not table(api, "messages")
    with pytest.raises(HTTPException, match="404"):
        api.http.portal.call(save, 4)


def test_active_cookie_and_idempotency_survive_application_restart(conversations):
    from app import main

    api = conversations
    session, token = create(api)
    identifier = chat(api, session)["id"]
    identity = api.http.portal.call(owner, api, token)

    async def save(repository):
        return await repository.save_turn(identity, identifier, "restart", question="Q", answer="A")

    original = api.http.portal.call(save, api.app.state.session_messages)
    api.close()
    restarted = main.create_application()
    with TestClient(restarted, base_url=ORIGIN) as client:
        restarted.state.anonymous_sessions.clock = api.clock
        cookie = mutation_headers(session, token)["Cookie"]
        assert client.get(BASE).status_code == 401
        headers = {"Cookie": cookie}
        assert client.get(BASE, headers=headers).json()["items"][0]["id"] == identifier
        assert client.get(BASE + "/" + identifier + "/messages", headers=headers).json()["items"][1]["content"] == "A"
        assert client.portal.call(save, restarted.state.session_messages) == original
        assert len(table(api, "messages")) == 2
        assert client.get(SESSION, headers=headers).json() == session.json()
        assert client.post(SESSION, headers={"Origin": ORIGIN}).status_code == 201
        assert client.get(BASE).json()["items"] == []
        assert client.get(BASE + "/" + identifier).status_code == 404


def test_indexed_selection_pdf_and_vector_survive_conversation_delete(indexed_conversations):
    api, index = indexed_conversations
    session, token = create(api)
    identifier, other = chat(api, session)["id"], chat(api, session)["id"]
    key, unindexed = add(api, session), add(api, session)
    headers = mutation_headers(session)
    identity = api.http.portal.call(owner, api, token)
    selected = BASE + "/" + identifier + "/documents"

    async def probe():
        async with api.app.state.session_operations.register(identity) as operation:
            return await index.probe(operation, identifier, UNIT)

    with pytest.raises(HTTPException, match="404"):
        api.http.portal.call(probe)
    assert api.http.put(selected, headers=headers, json={"document_ids": [key, unindexed]}).status_code == 200
    assert index_post(api, session, key).status_code == 200
    with pytest.raises(HTTPException, match="404"):
        api.http.portal.call(probe)
    assert api.http.put(selected, headers=headers, json={"document_ids": [key]}).status_code == 200
    assert api.http.portal.call(probe)["ids"][0]

    with sqlite3.connect(api.repo.path) as db:
        original_version = db.execute("SELECT index_version FROM temporary_documents WHERE id=?", (key,)).fetchone()[0]
        db.execute("UPDATE temporary_documents SET index_version='obsolete' WHERE id=?", (key,))
    with pytest.raises(IndexUnavailable):
        api.http.portal.call(probe)
    with sqlite3.connect(api.repo.path) as db:
        db.execute("UPDATE temporary_documents SET status='error' WHERE id=?", (key,))
    with pytest.raises(HTTPException, match="404"):
        api.http.portal.call(probe)
    with sqlite3.connect(api.repo.path) as db:
        db.execute("UPDATE temporary_documents SET status='ready' WHERE id=?", (key,))
        db.execute("UPDATE temporary_documents SET index_version=? WHERE id=?", (original_version, key))

    other_path = BASE + "/" + other
    assert api.http.put(other_path + "/documents", headers=headers,
                        json={"document_ids": [key, unindexed]}).status_code == 200
    assert api.http.delete(BASE + "/" + identifier, headers=headers).status_code == 204
    assert api.http.get(PDFs + "/" + key + "/content").status_code == 200
    assert collection(api, index, token).count() == 1
    assert api.http.get(other_path + "/documents").json()["document_ids"] == [key, unindexed]

    async def cite():
        return await api.app.state.session_messages.save_turn(identity, other, "historical", question="Q",
                    answer="A", citations=[{"file": "synthetic.pdf", "page": 1, "document_id": key}])

    api.http.portal.call(cite)
    assert api.http.delete(PDFs + "/" + key, headers=headers).status_code == 204
    assert api.http.get(other_path + "/documents").json()["document_ids"] == [unindexed]
    assert api.http.get(other_path + "/messages").json()["items"][1]["citations"][0]["document_id"] == key
    assert api.http.get(PDFs + "/" + key + "/content").status_code == 404
    assert api.http.put(other_path + "/documents", headers=headers, json={"document_ids": [key]}).status_code == 404


@pytest.mark.parametrize("competing", ["duplicate", "conflicting", "delete", "replace", "document_delete"])
def test_two_connection_conversation_races(conversations, monkeypatch, competing):
    api = conversations
    session, token = create(api)
    identifier = chat(api, session)["id"]
    identity = api.http.portal.call(owner, api, token)
    first_document, second_document = add(api, session), add(api, session)
    clock = api.clock

    async def race():
        from app.sessions.resources import ConversationRepository, DocumentRepository, SelectionRepository

        other = SessionRepository(api.repo.path, busy_timeout_ms=5000)
        await other.initialize()
        messages = api.app.state.session_messages
        selections = api.app.state.session_selections

        async def save(repo, answer="A"):
            return await repo.save_turn(identity, identifier, "same", question="Q", answer=answer)

        orders = {
            "duplicate": (lambda: save(messages), lambda: save(MessageRepository(other, clock))),
            "conflicting": (lambda: save(messages), lambda: save(MessageRepository(other, clock), "B")),
            "delete": (lambda: ConversationRepository(api.repo, clock).delete(identity, identifier),
                       lambda: save(MessageRepository(other, clock))),
            "replace": (lambda: selections.replace(identity, identifier, [first_document]),
                        lambda: SelectionRepository(other, clock).replace(identity, identifier, [second_document])),
            "document_delete": (lambda: DocumentRepository(api.repo, clock).request_deletion(identity, first_document),
                                lambda: SelectionRepository(other, clock).replace(identity, identifier, [first_document])),
        }
        try:
            return await overlap(monkeypatch, api.repo, orders[competing][0], other, orders[competing][1])
        finally:
            await other.close()

    first, second = api.http.portal.call(race)
    assert not isinstance(first, BaseException)
    if competing == "duplicate":
        assert first == second and len(table(api, "messages")) == 2
    elif competing == "conflicting":
        assert isinstance(second, ResourceConflict) and len(table(api, "messages")) == 2
        assert table(api, "messages")[1][5] == "A"
    elif competing == "replace":
        assert second == (second_document,)
        assert [row[2] for row in table(api, "selections")] == [second_document]
    else:
        assert isinstance(second, HTTPException) and second.status_code == 404
        assert not table(api, "selections") and not table(api, "messages")


@pytest.mark.parametrize("kind", ["create", "selection", "turn"])
def test_publish_crossing_expiry_rolls_back_and_retains_cleanup(conversations, monkeypatch, kind):
    api = conversations
    session, token = create(api)
    identity = api.http.portal.call(owner, api, token)
    conversation = chat(api, session)["id"]
    doc = add(api, session)
    before = [table(api, name) for name in ("conversations", "selections", "messages")]
    original = api.repo.fenced_write

    async def cross_deadline(owner, clock, mutation, **options):
        def write(db, key):
            result = mutation(db, key)
            api.clock.advance(3600)
            return result
        return await original(owner, clock, write, **options)

    monkeypatch.setattr(api.repo, "fenced_write", cross_deadline)
    ops = {
        "create": lambda: api.app.state.session_conversations.create(identity, title="Too late"),
        "selection": lambda: api.app.state.session_selections.replace(identity, conversation, [doc]),
        "turn": lambda: api.app.state.session_messages.save_turn(identity, conversation, "late", question="Q", answer="A"),
    }
    with pytest.raises(HTTPException, match="401"):
        api.http.portal.call(ops[kind])
    assert [table(api, name) for name in ("conversations", "selections", "messages")] == before
    assert api.http.get(BASE).status_code == 401

    async def assert_pending():
        journal = CleanupJournal(api.repo, api.clock)
        claim = await journal.claim()
        assert claim.owner_id == identity.owner_id
        assert not await journal.complete(claim, no_stores=True)

    api.http.portal.call(assert_pending)
