"""Physical cleanup through the production lifecycle with disposable stores."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from fastapi.testclient import TestClient
import pytest
from chromadb.errors import NotFoundError

from app.sessions.journal import CleanupJournal
from app.sessions.cleanup import reconcile_startup
from test_anonymous_session_api import ORIGIN, api, create, mutation_headers
from test_session_documents import BASE, pdf_api, rows
from test_session_conversations import indexed_conversations, chat, table
from test_session_vector_index import UNIT, add, collection, index_api, index_post, owner


@pytest.fixture
def cleanup_api(indexed_conversations, monkeypatch):
    api, index = indexed_conversations
    monkeypatch.setattr(index, "_embed", lambda texts: [UNIT[:] for _ in texts])
    return api, index


def seed(api, *, indexed=True):
    session, token = create(api)
    identity = api.http.portal.call(owner, api, token)
    document = add(api, session)
    if indexed:
        assert index_post(api, session, document).status_code == 200
    conversation = chat(api, session)["id"]
    messages = api.app.state.session_messages

    async def insert():
        await messages.save_turn(identity, conversation, "fixture", question="Synthetic question",
                                 answer="Synthetic answer",
                                 citations=[{"file": "synthetic.pdf", "page": 1, "document_id": document}])
        await api.app.state.session_selections.replace(identity, conversation, [document])

    api.http.portal.call(insert)
    return session, token, identity, document, conversation


def directory(api, identity):
    pdf = api.app.state.session_pdfs
    return pdf.root / pdf.owner_directory_name(identity.owner_id)


def state(api, identity):
    with sqlite3.connect(api.repo.path) as db:
        return db.execute("""SELECT state,attempts,failure FROM session_cleanup_jobs WHERE owner_id=?""",
                          (identity.owner_id,)).fetchone()


def revoke(api, session, token):
    return api.http.delete("/api/v1/session", headers=mutation_headers(session, token))


def sweep(api):
    return api.http.portal.call(api.app.state.session_lifecycle.sweep)


def owned_count(api, owner_id):
    with sqlite3.connect(api.repo.path) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return [db.execute(f"SELECT count(*) FROM temporary_{name} WHERE owner_id=?",
                           (owner_id,)).fetchone()[0]
                for name in ("documents", "conversations", "messages", "selections")]


@pytest.mark.parametrize("terminal", ["revocation", "expiry"])
def test_physical_deletion_scoped_to_terminal_owner(cleanup_api, terminal):
    api, index = cleanup_api
    first, token, identity, doc, conversation = seed(api)
    owned = directory(api, identity)
    # A canonical partial left with no document row belongs to the verified
    # owner directory and must not be missed by SQL-only cleanup.
    partial = owned / ("doc_" + "1" * 32 + ".part")
    partial.touch(mode=0o600)
    scope = collection(api, index, token).name
    assert index._client.get_collection(scope).count() > 0
    other = owned.parent / "operator-owned"
    other.mkdir(mode=0o700)
    sentinel = other / "keep.txt"
    sentinel.write_text("synthetic", encoding="utf-8")
    api.http.cookies.clear()
    if terminal == "expiry":
        api.clock.advance(1)
    foreign, foreign_token, stranger, foreign_doc, _ = seed(api)
    foreign_scope = collection(api, index, foreign_token).name
    assert sweep(api) and owned_count(api, identity.owner_id) == [1, 1, 2, 1]
    if terminal == "revocation":
        result = revoke(api, first, token)
        assert result.status_code == 204 and result.headers.get_list("set-cookie")
        assert owned.exists() and state(api, identity)[0] == "pending"
    else:
        api.clock.advance(3599)
        assert api.http.get(BASE, headers={"Cookie": mutation_headers(first, token)["Cookie"]}).status_code == 401
    assert sweep(api)
    assert state(api, identity) == ("complete", 1, None)
    assert not owned.exists()
    with pytest.raises(NotFoundError):
        index._client.get_collection(scope)
    assert owned_count(api, identity.owner_id) == [0, 0, 0, 0]
    assert owned_count(api, stranger.owner_id) == [1, 1, 2, 1]
    assert index._client.get_collection(foreign_scope).count() > 0
    assert (directory(api, stranger) / f"{foreign_doc}.pdf").exists() and sentinel.exists()
    assert sweep(api) and state(api, identity) == ("complete", 1, None)


@pytest.mark.parametrize("fault", ["link", "filesystem", "vector", "verify", "sqlite"])
def test_failures_retain_obligation_and_recovery_metadata(cleanup_api, monkeypatch, fault):
    api, index = cleanup_api
    session, token, identity, doc, _ = seed(api)
    owned = directory(api, identity)
    pdfs = api.app.state.session_pdfs
    scope = collection(api, index, token).name
    target = owned.parent / "outside.pdf"
    if fault == "link":
        target.write_bytes(b"outside")
        (owned / ("doc_" + "2" * 32 + ".part")).symlink_to(target)
    elif fault == "sqlite":
        with sqlite3.connect(api.repo.path) as db:
            db.execute("""CREATE TRIGGER refuse_cleanup BEFORE DELETE ON temporary_documents
                BEGIN SELECT RAISE(ABORT,'synthetic'); END""")

    def fail(*args, **kwargs):
        raise PermissionError("private diagnostic marker")

    assert revoke(api, session, token).status_code == 204
    with monkeypatch.context() as patch:
        if fault == "filesystem":
            patch.setattr(pdfs, "_cleanup_owner", fail)
        elif fault == "vector":
            patch.setattr(index._client, "delete_collection", fail)
        elif fault == "verify":
            original = index._cleanup_collection

            def verify(scope, *, delete=False):
                return original(scope, delete=True) if delete else False

            patch.setattr(index, "_cleanup_collection", verify)
        assert sweep(api)
        assert state(api, identity)[0] == "retry"
        assert owned_count(api, identity.owner_id) == [1, 1, 2, 1]
        assert sweep(api) and state(api, identity)[1] == 1
    if fault == "link":
        assert target.read_bytes() == b"outside"
        (owned / ("doc_" + "2" * 32 + ".part")).unlink()
    elif fault == "sqlite":
        with sqlite3.connect(api.repo.path) as db:
            db.execute("DROP TRIGGER refuse_cleanup")
    api.clock.advance(5)
    assert sweep(api) and state(api, identity) == ("complete", 2, None)
    assert not owned.exists() and owned_count(api, identity.owner_id) == [0, 0, 0, 0]
    with pytest.raises(NotFoundError):
        index._client.get_collection(scope)


def test_cleanup_drains_live_operation_before_deleting(cleanup_api):
    api, index = cleanup_api
    session, token, identity, _, _ = seed(api)
    lifecycle = api.app.state.session_lifecycle
    lifecycle.drain_seconds = 0.02

    async def wait_for_writer():
        async with api.app.state.session_operations.register(identity) as work:
            assert (await api.app.state.anonymous_sessions.revoke(token)).owner_id == identity.owner_id
            assert work.cancelled.is_set()
            assert await lifecycle.sweep()
            assert state(api, identity)[0] == "retry"
            assert directory(api, identity).is_dir()
            assert work in api.app.state.session_operations._operations
        api.clock.advance(5)
        assert await lifecycle.sweep()

    api.http.portal.call(wait_for_writer)
    assert state(api, identity) == ("complete", 2, None)


@pytest.mark.parametrize("stage", ["before", "after_file", "after_vectors"])
def test_restart_recovers_stale_claim_and_partial_external_deletion(cleanup_api, monkeypatch, stage):
    from app import main
    api, index = cleanup_api
    session, token, identity, doc, _ = seed(api)
    scope = collection(api, index, token).name
    pdfs = api.app.state.session_pdfs
    assert revoke(api, session, token).status_code == 204
    journal = CleanupJournal(api.repo, api.clock)
    claim = api.http.portal.call(journal.claim)
    assert claim.owner_id == identity.owner_id
    if stage != "before":
        (directory(api, identity) / f"{doc}.pdf").unlink()
    if stage == "after_vectors":
        index._client.delete_collection(scope)
    # A second application lifespan opens persisted state with a fresh
    # coordinator and must recover the stale lease. Nothing may renew it.
    service = main.AnonymousSessionService
    monkeypatch.setattr(main, "AnonymousSessionService", lambda *a, **kw: service(*a, clock=api.clock, **kw))
    api.clock.advance(30)
    api.close()
    with TestClient(main.create_application(), base_url=ORIGIN) as fresh:
        assert state(api, identity) == ("retry", 1, "interrupted")
        api.clock.advance(5)
        assert fresh.portal.call(fresh.app.state.session_lifecycle.sweep)
        assert fresh.get(BASE, headers={"Cookie": mutation_headers(session, token)["Cookie"]}).status_code == 401
    assert state(api, identity) == ("complete", 2, None)
    assert not directory(api, identity).exists()
    assert owned_count(api, identity.owner_id) == [0, 0, 0, 0]


@pytest.mark.parametrize("kind", ["uploading", "processing", "deleting", "missing_ready"])
def test_interrupted_active_document_startup_reconciliation(cleanup_api, kind):
    api, index = cleanup_api
    session, token, identity, doc, _ = seed(api, indexed=kind != "uploading")
    pdf = directory(api, identity) / f"{doc}.pdf"
    if kind == "uploading":
        # A publication handoff can leave two names for the draft inode.
        import os
        os.link(pdf, pdf.with_suffix(".part"))
    elif kind == "missing_ready":
        pdf.unlink()
    if kind != "missing_ready":
        with sqlite3.connect(api.repo.path) as db:
            db.execute("UPDATE temporary_documents SET status=? WHERE id=?", (kind, doc))
    lifecycle = api.app.state.session_lifecycle
    api.http.portal.call(reconcile_startup, api.app.state.session_pdfs, lifecycle.handlers[1])
    row = next(row for row in rows(api) if row["id"] == doc)
    assert row["status"] == {"uploading": "error", "processing": "error", "deleting": "deleting",
                             "missing_ready": "deleting"}[kind]
    assert pdf.exists() == (kind == "processing")
    assert not pdf.with_suffix(".part").exists()
    if kind != "uploading":
        remaining = collection(api, index, token).count()
        assert remaining == (1 if kind == "missing_ready" else 0)


def test_disabled_resource_features_still_clean_existing_stores(cleanup_api, monkeypatch):
    from app import main
    api, index = cleanup_api
    session, token, identity, _, _ = seed(api)
    scope = collection(api, index, token).name
    assert revoke(api, session, token).status_code == 204
    service = main.AnonymousSessionService
    monkeypatch.setattr(main, "AnonymousSessionService", lambda *a, **kw: service(*a, clock=api.clock, **kw))
    for field in ("anonymous_pdf_enabled", "anonymous_index_enabled", "anonymous_conversations_enabled"):
        monkeypatch.setattr(main._settings, field, False)
    api.close()
    with TestClient(main.create_application(), base_url=ORIGIN) as fresh:
        assert state(api, identity) == ("complete", 1, None)
        assert fresh.get("/openapi.json").status_code == 200
        vectors = fresh.app.state.session_lifecycle.handlers[1]

        def persisted_collections():
            return vectors._storage(
                lambda handle: [] if handle is None else [col.name for col in handle._client.list_collections()]
            )

        assert scope not in fresh.portal.call(vectors.pdfs._io, persisted_collections)
    assert not directory(api, identity).exists()
    assert owned_count(api, identity.owner_id) == [0, 0, 0, 0]


def test_unrelated_requests_and_storage_survive_blocked_cleanup(cleanup_api, monkeypatch, tmp_path):
    api, index = cleanup_api
    first, token, identity, _, _ = seed(api)
    api.http.cookies.clear()
    other, other_token, stranger, document, _ = seed(api)
    sentinel_paths = [tmp_path / name / "fixture" for name in ("account", "model-cache", "research")]
    for path in sentinel_paths:
        path.parent.mkdir()
        path.write_bytes(b"synthetic unrelated resource")
    pdfs = api.app.state.session_pdfs
    entered, release = Event(), Event()
    original = pdfs._cleanup_owner

    def block(key, *, delete=False):
        if key == identity.owner_id and delete:
            entered.set()
            assert release.wait(5)
        return original(key, delete=delete)

    assert revoke(api, first, token).status_code == 204
    monkeypatch.setattr(pdfs, "_cleanup_owner", block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(sweep, api)
        try:
            assert entered.wait(5)
            headers = {"Cookie": mutation_headers(other, other_token)["Cookie"]}
            got = api.http.get(BASE + "/" + document + "/content", headers=headers)
            assert got.status_code == 200 and got.content.startswith(b"%PDF-")
            assert owned_count(api, identity.owner_id) == [1, 1, 2, 1]
        finally:
            release.set()
        assert pending.result(timeout=5)
    assert all(p.read_bytes() == b"synthetic unrelated resource" for p in sentinel_paths)
    assert owned_count(api, stranger.owner_id) == [1, 1, 2, 1]


def test_legacy_no_stores_outcome_is_reopened_before_purge(cleanup_api):
    api, _ = cleanup_api
    session, token = create(api)
    identity = api.http.portal.call(owner, api, token)
    owned = directory(api, identity)
    owned.mkdir(mode=0o700)
    (owned / ("doc_" + "3" * 32 + ".part")).touch(mode=0o600)
    assert revoke(api, session, token).status_code == 204
    journal = CleanupJournal(api.repo, api.clock)

    async def legacy_complete():
        claim = await journal.claim()
        assert await journal.complete(claim, no_stores=True)

    api.http.portal.call(legacy_complete)
    assert owned.exists() and state(api, identity) == ("complete", 1, None)
    assert sweep(api)
    assert not owned.exists()
    assert state(api, identity) == ("complete", 2, None)
