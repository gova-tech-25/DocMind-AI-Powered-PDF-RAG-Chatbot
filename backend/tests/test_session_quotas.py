"""Quota accounting with isolated SQLite, real private files and Chroma."""

import asyncio
from io import BytesIO
import sqlite3
import sys
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app.sessions.quotas import QuotaExceeded
from app.sessions.repository import SessionRepository
from app.sessions.resources import DocumentRepository
from test_anonymous_session_api import ORIGIN, api, create, mutation_headers
from test_session_documents import BASE, PDF, files, pdf_api, rows, upload
from test_session_vector_index import add, collection, docrow, fake_index, index_api, index_post, owner, pdf


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Private Linux resource stores")


def charge(row):
    return tuple(row[name] for name in ("quota_document", "pdf_bytes_charge", "text_charge", "index_units_charge"))


@pytest.mark.parametrize("resource", ["document", "pdf_bytes"])
def test_exact_upload_quota_and_verified_delete_release(pdf_api, monkeypatch, resource):
    api = pdf_api
    settings = api.settings
    monkeypatch.setattr(settings, "anonymous_session_max_documents", 1 if resource == "document" else 2)
    monkeypatch.setattr(settings, "anonymous_session_max_pdf_bytes", len(PDF) if resource == "pdf_bytes" else len(PDF)*2)
    session, _ = create(api)
    stored = upload(api, session)
    assert stored.status_code == 201
    identifier = stored.json()["id"]
    assert charge(docrow(api, identifier)) == (1, len(PDF), 0, 0)
    rejected = upload(api, session)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == f"session_{resource}_quota"
    assert len(files(api)) == len(rows(api)) == 1
    with monkeypatch.context() as patch:
        def unavailable(*args):
            raise OSError("synthetic PDF store outage")
        patch.setattr(api.app.state.session_pdfs, "_remove", unavailable)
        assert api.http.delete(f"{BASE}/{identifier}", headers=mutation_headers(session)).status_code == 503
    assert charge(docrow(api, identifier)) == (1, len(PDF), 0, 0)
    assert api.http.delete(f"{BASE}/{identifier}", headers=mutation_headers(session)).status_code == 204
    assert charge(docrow(api, identifier)) == (0, 0, 0, 0)
    assert upload(api, session).status_code == 201


def test_batch_upload_charges_each_accepted_file(pdf_api, monkeypatch):
    api = pdf_api
    monkeypatch.setattr(api.settings, "anonymous_session_max_documents", 3)
    monkeypatch.setattr(api.settings, "anonymous_session_max_pdf_bytes", 2 * len(PDF))
    session, _ = create(api)
    incoming = [("files", (f"{i}.pdf", PDF, "application/pdf")) for i in range(3)]
    result = api.http.post(f"{BASE}/upload-multi", files=incoming, headers=mutation_headers(session))
    assert result.status_code == 200
    assert [item["error"] for item in result.json()] == [None, None, "session_pdf_bytes_quota"]
    assert len(files(api)) == 2
    assert sum(row["pdf_bytes_charge"] for row in rows(api)) == 2 * len(PDF)


@pytest.mark.parametrize("resource", ["document", "pdf_bytes"])
def test_pending_upload_race_across_sqlite_connections(pdf_api, monkeypatch, resource):
    api = pdf_api
    monkeypatch.setattr(api.settings, "anonymous_session_max_documents", 1 if resource == "document" else 2)
    monkeypatch.setattr(api.settings, "anonymous_session_max_pdf_bytes", len(PDF) if resource == "pdf_bytes" else len(PDF)*2)
    _, token = create(api)

    async def race():
        identity = await owner(api, token)
        independent = SessionRepository(api.repo.path)
        await independent.initialize()
        try:
            async def reserve(repository):
                docs = DocumentRepository(repository, api.clock)
                return await docs.create(identity, filename="pending.pdf", file_size=0,
                                         settings=api.settings, upload_size=len(PDF))
            outcome = await asyncio.gather(reserve(api.repo), reserve(independent), return_exceptions=True)
        finally:
            await independent.close()
        accepted = [r for r in outcome if isinstance(r, dict)]
        refused = [r for r in outcome if isinstance(r, QuotaExceeded)]
        assert len(accepted) == len(refused) == 1
        assert refused[0].detail["code"] == f"session_{resource}_quota"
        assert charge(accepted[0]) == (1, len(PDF), 0, 0)
        assert accepted[0]["status"] == "uploading"

    api.http.portal.call(race)
    assert not files(api)  # The durable draft alone held the quota.


@pytest.mark.parametrize("event", ["failure", "oversize", "cancel"])
def test_aborted_pending_copy_releases_capacity(pdf_api, monkeypatch, event):
    api = pdf_api
    monkeypatch.setattr(api.settings, "anonymous_session_max_documents", 1)
    monkeypatch.setattr(api.settings, "anonymous_session_max_pdf_bytes", len(PDF))
    session, token = create(api)

    async def exercise():
        storage = api.app.state.session_pdfs
        coordinator = api.app.state.session_operations
        identity = await owner(api, token)
        reading, resume = asyncio.Event(), asyncio.Event()
        source = BytesIO(PDF + (b"x" if event == "oversize" else b""))

        async def read(size):
            if size != 5:
                reading.set()
                await resume.wait()
                if event == "failure":
                    raise OSError("synthetic read failure")
            return source.read(size)

        async def write():
            async with coordinator.register(identity) as operation:
                return await storage.save(operation, SimpleNamespace(filename="pending.pdf", size=None, read=read))

        task = asyncio.create_task(write())
        try:
            await asyncio.wait_for(reading.wait(), 3)
            assert charge(rows(api)[0]) == (1, len(PDF), 0, 0)
            assert files(api)[0].suffix == ".part"
            if event == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                resume.set()
                with pytest.raises(HTTPException) as exc:
                    await task
                assert exc.value.status_code == (409 if event == "oversize" else 503)
        finally:
            resume.set()
            await asyncio.gather(task, return_exceptions=True)

    api.http.portal.call(exercise)
    assert not files(api)
    assert charge(rows(api)[0]) == (0, 0, 0, 0)
    assert upload(api, session).status_code == 201


@pytest.mark.parametrize("resource", ["text", "chunk", "vector"])
def test_exact_index_quota_reprocessing_and_owner_isolation(fake_index, monkeypatch, resource):
    api, index = fake_index
    key, value = {"text": ("anonymous_session_max_text_characters", 8),
                  "chunk": ("anonymous_session_max_chunks", 2),
                  "vector": ("anonymous_session_max_vectors", 2)}[resource]
    monkeypatch.setattr(api.settings, key, value)
    session, token = create(api)
    first = add(api, session, pdf("abcd", "efgh"))
    blocked = add(api, session, pdf("z"))
    for _ in range(2):
        assert index_post(api, session, first).status_code == 200
        assert charge(docrow(api, first))[2:] == (8, 2)
        assert collection(api, index, token).count() == 2
    result = index_post(api, session, blocked)
    assert result.status_code == 409
    assert result.json()["detail"]["code"] == f"session_{resource}_quota"
    assert charge(docrow(api, blocked))[2:] == (0, 0)
    api.http.cookies.clear()
    other, other_token = create(api)
    second = add(api, other, pdf("abcd", "efgh"))
    assert index_post(api, other, second).status_code == 200
    assert index_post(api, other, first).status_code == 404
    assert collection(api, index, other_token).count() == 2


@pytest.mark.parametrize("resource", ["text", "chunk", "vector"])
def test_remaining_budget_caps_worker_and_split_before_embedding(fake_index, monkeypatch, resource):
    api, index = fake_index
    key, value = {"text": ("anonymous_session_max_text_characters", 7),
                  "chunk": ("anonymous_session_max_chunks", 2),
                  "vector": ("anonymous_session_max_vectors", 2)}[resource]
    monkeypatch.setattr(api.settings, key, value)
    session, token = create(api)
    first = add(api, session, pdf("abcd"))
    second = add(api, session, pdf("efgh", "i"))
    assert index_post(api, session, first).status_code == 200
    original = index._embed

    def forbidden(*args):
        pytest.fail("An over-budget index reached embeddings")

    with monkeypatch.context() as patch:
        patch.setattr(index, "_embed", forbidden)
        denied = index_post(api, session, second)
    assert denied.status_code == 409
    assert denied.json()["detail"]["code"] == f"session_{resource}_quota"
    assert docrow(api, second)["status"] == "error"
    assert charge(docrow(api, second))[2:] == (0, 0)
    assert collection(api, index, token).count() == 1
    assert index._embed is original
    assert api.http.delete(f"{BASE}/{first}", headers=mutation_headers(session)).status_code == 204
    assert index_post(api, session, second).status_code == 200


def test_pending_index_budget_is_durable_across_sqlite_connections(fake_index, monkeypatch):
    api, index = fake_index
    monkeypatch.setattr(api.settings, "anonymous_session_max_text_characters", 8)
    session, token = create(api)
    identifiers = [add(api, session) for _ in range(2)]

    async def race():
        from app.sessions.authorization import SessionAuthorizer
        from app.sessions.operations import OperationCoordinator
        from app.sessions.service import AnonymousSessionService

        identity = await owner(api, token)
        independent = SessionRepository(api.repo.path)
        await independent.initialize()
        try:
            service = AnonymousSessionService(independent, clock=api.clock)
            a = api.app.state.session_operations
            b = OperationCoordinator(SessionAuthorizer(service, api.settings))

            async def reserve(coordinator, identifier):
                async with coordinator.register(identity) as operation:
                    return await index._state(operation, identifier, start=True, clock=api.clock)

            results = await asyncio.gather(reserve(a, identifiers[0]), reserve(b, identifiers[1]), return_exceptions=True)
            assert sum(isinstance(result, QuotaExceeded) for result in results) == 1, results
            granted = next(result for result in results if isinstance(result, dict))
            assert granted["text_charge"] == 8 and granted["status"] == "processing"
        finally:
            await independent.close()

    api.http.portal.call(race)
    assert sum(docrow(api, identifier)["text_charge"] for identifier in identifiers) == 8
    assert not index._client.list_collections()


def test_failed_vector_cleanup_keeps_charge_until_verified_retry(fake_index, monkeypatch):
    from chromadb.api.models.Collection import Collection

    api, index = fake_index
    monkeypatch.setattr(api.settings, "anonymous_session_max_vectors", 2)
    session, token = create(api)
    first = add(api, session, pdf("abcd", "efgh"))
    second = add(api, session, pdf("z"))
    upsert = Collection.upsert
    remove = index._remove

    def fail_after_part(col, **values):
        upsert(col, **{key: value[:1] for key, value in values.items()})
        raise RuntimeError("synthetic partial index")

    def refuse_cleanup(col, scope, identifier):
        if col.get(where={"document_id": identifier}, include=[])["ids"]:
            raise OSError("synthetic Chroma cleanup outage")
        remove(col, scope, identifier)

    with monkeypatch.context() as patch:
        patch.setattr(Collection, "upsert", fail_after_part)
        patch.setattr(index, "_remove", refuse_cleanup)
        result = index_post(api, session, first)
        assert result.status_code == 503
        assert result.json()["detail"]["code"] == "vector_cleanup_pending"
    assert docrow(api, first)["status"] == "error"
    assert charge(docrow(api, first))[2:] == (8, 2)
    assert collection(api, index, token).count() == 1
    assert index_post(api, session, second).json()["detail"]["code"] == "session_vector_quota"
    assert index_post(api, session, first).status_code == 200
    assert charge(docrow(api, first))[2:] == (8, 2)
    assert collection(api, index, token).count() == 2


def test_restart_keeps_ready_charges_and_releases_verified_pending_work(fake_index, monkeypatch):
    from app import main

    api, index = fake_index
    session, token = create(api)
    ready, interrupted = add(api, session, pdf("ready")), add(api, session, pdf("interrupted"))
    for identifier in (ready, interrupted):
        assert index_post(api, session, identifier).status_code == 200
    before = charge(docrow(api, ready))
    prior_charge = charge(docrow(api, interrupted))
    storage = api.app.state.session_pdfs

    async def simulate():
        identity = await owner(api, token)
        async with api.app.state.session_operations.register(identity) as operation:
            await index._state(operation, interrupted, start=True, clock=api.clock)
        draft = await storage.documents.create(identity, filename="pending.pdf", file_size=0,
                                               settings=api.settings, upload_size=len(PDF))
        await storage._io(storage._chunk, draft, ".part", PDF, start=True)
        return draft["id"]

    draft = api.http.portal.call(simulate)
    assert charge(docrow(api, draft)) == (1, len(PDF), 0, 0)
    assert charge(docrow(api, interrupted))[2] > prior_charge[2]
    service = main.AnonymousSessionService
    monkeypatch.setattr(main, "AnonymousSessionService", lambda *a, **kw: service(*a, clock=api.clock, **kw))
    api.close()
    with TestClient(main.create_application(), base_url=ORIGIN) as restarted:
        stored = restarted.get(BASE, headers={"Cookie": mutation_headers(session, token)["Cookie"]})
        assert stored.status_code == 200
        assert charge(docrow(api, ready)) == before
        assert docrow(api, interrupted)["status"] == "error"
        assert charge(docrow(api, interrupted))[2:] == (0, 0)
        assert charge(docrow(api, draft)) == (0, 0, 0, 0)
        assert not any(file.suffix == ".part" for file in files(api))


@pytest.mark.parametrize("event", ["revocation", "expiry"])
def test_terminal_cleanup_keeps_charges_until_stores_are_verified(fake_index, monkeypatch, event):
    api, _ = fake_index
    session, token = create(api)
    identifier = add(api, session, pdf("terminal"))
    assert index_post(api, session, identifier).status_code == 200
    assert charge(docrow(api, identifier))[2:] == (8, 1)
    storage = api.app.state.session_pdfs
    lifecycle = api.app.state.session_lifecycle
    if event == "revocation":
        api.http.portal.call(api.app.state.anonymous_sessions.revoke, token)
    else:
        api.clock.advance(3600)
    with monkeypatch.context() as patch:
        patch.setattr(storage, "_cleanup_owner", lambda *args, **kwargs: False)
        assert api.http.portal.call(lifecycle.sweep)
        assert charge(docrow(api, identifier))[2:] == (8, 1)
    api.clock.advance(5)
    assert api.http.portal.call(lifecycle.sweep)
    assert not rows(api) and not files(api)


def test_v4_migration_preserves_ready_metadata_and_holds_unknown_pending_bytes(fake_index):
    api, index = fake_index
    session, token = create(api)
    ready = add(api, session, pdf("migrated"))
    assert index_post(api, session, ready).status_code == 200

    async def migrate():
        identity = await owner(api, token)
        pending = await index.pdfs.documents.create(identity, filename="prior.pdf", file_size=0)
        await api.repo.close()
        try:
            with sqlite3.connect(api.repo.path) as db:
                db.execute("DROP INDEX temporary_document_quota")
                for column in ("quota_document", "pdf_bytes_charge", "text_charge", "index_units_charge"):
                    db.execute(f"ALTER TABLE temporary_documents DROP COLUMN {column}")
                db.execute("PRAGMA user_version=4")
        finally:
            await api.repo.initialize()
        assert docrow(api, ready)["status"] == "ready"
        assert charge(docrow(api, ready))[1:] == (docrow(api, ready)["file_size"], 4_000_000, 1)
        assert charge(docrow(api, pending["id"])) == (1, None, 0, 0)

    api.http.portal.call(migrate)
    assert upload(api, session).json()["detail"]["code"] == "session_pdf_bytes_quota"
    assert index_post(api, session, ready).status_code == 200
    assert charge(docrow(api, ready))[2:] == (8, 1)
    api.http.portal.call(index.pdfs.recover_interrupted)
    assert upload(api, session).status_code == 201


@pytest.mark.parametrize("stage", ["upload", "index"])
def test_lost_commit_acknowledgement_preserves_committed_charge(fake_index, monkeypatch, stage):
    from app.sessions.operations import SessionOperation
    from app.sessions.repository import SessionStoreUnavailable

    api, index = fake_index
    session, token = create(api)
    payload = pdf("commit proof")
    if stage == "upload":
        write = SessionOperation.sqlite_write

        async def lost_acknowledgement(operation, mutation):
            result = await write(operation, mutation)
            if isinstance(result, dict) and result.get("status") == "processing":
                raise SessionStoreUnavailable()
            return result

        with monkeypatch.context() as patch:
            patch.setattr(SessionOperation, "sqlite_write", lost_acknowledgement)
            assert upload(api, session, payload=payload).status_code == 503
        stored, = rows(api)
        assert stored["status"] == "processing"
        assert charge(stored) == (1, len(payload), 0, 0)
        assert files(api)[0].read_bytes() == payload
    else:
        identifier = add(api, session, payload)
        state = index._state

        async def lost_acknowledgement(*args, **kwargs):
            result = await state(*args, **kwargs)
            if kwargs.get("ready"):
                raise SessionStoreUnavailable()
            return result

        with monkeypatch.context() as patch:
            patch.setattr(index, "_state", lost_acknowledgement)
            assert index_post(api, session, identifier).status_code == 503
        assert docrow(api, identifier)["status"] == "ready"
        assert charge(docrow(api, identifier)) == (1, len(payload), 12, 1)
        assert collection(api, index, token).count() == 1
        assert index_post(api, session, identifier).status_code == 200
        assert collection(api, index, token).count() == 1
