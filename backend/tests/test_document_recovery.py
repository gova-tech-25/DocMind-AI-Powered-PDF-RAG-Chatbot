"""Reconciliation ordering, physical proof, overload and shutdown drains."""

import asyncio
from threading import Event

from fastapi import HTTPException
import pytest

from app.core.resource_admission import private_runtime_lease
from app.sessions.cleanup import DocumentRecovery
from test_anonymous_session_api import api, create
from test_session_documents import PDF, pdf_api
from test_session_vector_index import add, docrow, fake_index, index_api, index_post, owner


def test_recovery_paginates_past_ambiguous_draft_and_verifies_before_releasing(fake_index, tmp_path, monkeypatch):
    api, index = fake_index
    _, token = create(api)
    storage = index.pdfs
    lifecycle = api.app.state.session_lifecycle
    recovery = DocumentRecovery(storage, lifecycle.handlers[1])
    sentinel = tmp_path / "unrelated.pdf"
    sentinel.write_bytes(b"unrelated sentinel")

    async def run():
        identity = await owner(api, token)
        drafts = []
        for digit in ("1", "2"):
            draft = await storage.documents.create(
                identity, identifier="doc_" + digit * 32, filename="draft.pdf",
                file_size=0, settings=api.settings, upload_size=len(PDF),
            )
            await storage._io(storage._chunk, draft, ".part", PDF, start=True)
            drafts.append(draft)
        initial, following = drafts
        first_part = storage.root / storage.owner_directory_name(identity.owner_id) / (initial["id"] + ".part")
        first_part.unlink()
        first_part.symlink_to(sentinel)
        # Low-space and saturated execution admission must not fence cleanup.
        monkeypatch.setattr(index.admission.disk, "_filesystem", lambda path: (1, 0))
        async with index.admission.index.claim(identity.owner_id):
            first = await recovery.step(limit=1)
            assert first == {"completed": 0, "deferred": 0, "unresolved": 1, "more": True}
            assert docrow(api, initial["id"])["pdf_bytes_charge"] == len(PDF)
            acquired, release = asyncio.Event(), asyncio.Event()

            async def hold_request_claim():
                with storage.claim(following["id"]):
                    acquired.set()
                    await release.wait()

            request = asyncio.create_task(hold_request_claim())
            try:
                await asyncio.wait_for(acquired.wait(), 3)
                busy = await recovery.step(limit=1)
                assert busy == {"completed": 0, "deferred": 1, "unresolved": 0, "more": False}
                assert docrow(api, following["id"])["status"] == "uploading"
            finally:
                release.set()
                await request
            second = await recovery.step(limit=2)
            assert second["completed"] == 1 and second["unresolved"] == 1
            assert docrow(api, following["id"])["pdf_bytes_charge"] == 0
            assert first_part.is_symlink() and sentinel.read_bytes() == b"unrelated sentinel"
            first_part.unlink()
            assert (await recovery.step(limit=2))["completed"] == 1
            assert docrow(api, initial["id"])["quota_document"] == 0
            assert (await recovery.step(limit=2))["completed"] == 0

    api.http.portal.call(run)


def test_missing_charged_root_retries_terminal_cleanup_under_overload(fake_index, monkeypatch):
    api, index = fake_index
    session, token = create(api)
    identifier = add(api, session)
    assert index_post(api, session, identifier).status_code == 200
    root = index.pdfs.root
    detached = root.with_name("test-detached-pdfs")

    async def run():
        identity = await owner(api, token)
        lifecycle = api.app.state.session_lifecycle
        await api.app.state.anonymous_sessions.revoke(token)
        root.rename(detached)
        try:
            monkeypatch.setattr(index.admission.disk, "_filesystem", lambda path: (1, 0))
            async with index.admission.index.claim(identity.owner_id):
                assert await lifecycle.sweep()
                held = docrow(api, identifier)
                assert held["pdf_bytes_charge"] > 0 and held["index_units_charge"] == 1
                details = await lifecycle.snapshot()
                assert details["journal"]["retry"] == 1
                assert list(detached.rglob("*.pdf"))
        finally:
            detached.rename(root)
        api.clock.advance(5)
        async with index.admission.index.claim(identity.owner_id):
            assert await lifecycle.sweep()
        assert await api.repo._transaction(lambda db: db.execute(
            "SELECT COUNT(*) FROM temporary_documents WHERE id=?", (identifier,),
        ).fetchone()[0]) == 0
        assert not list(root.rglob("*.pdf"))

    api.http.portal.call(run)


async def test_shutdown_keeps_lease_stores_and_permit_until_native_work_drains(monkeypatch, tmp_path):
    from app import main
    from app.ownership import OwnerType, _issue_owner

    entered, release = Event(), Event()
    events = []

    async def noop(*args):
        pass

    async def close_database():
        events.append("database-closed")

    for patch in ("init_database", "_warm_embeddings"):
        monkeypatch.setattr(main, patch, noop)
    monkeypatch.setattr(main, "warm_prompt_templates", lambda: None)
    monkeypatch.setattr(main, "close_database", close_database)
    monkeypatch.setattr(main._settings, "anonymous_session_drain_seconds", 0.05)
    session_path = tmp_path / "restricted" / "sessions.sqlite3"
    monkeypatch.setattr(main._settings, "anonymous_session_db_path", str(session_path))
    app = main.create_application()

    def native():
        entered.set()
        assert release.wait(5)

    worker = None
    try:
        async with main.lifespan(app):
            service = app.state.anonymous_sessions
            created = await service.create()
            identity = _issue_owner(OwnerType.SESSION, created.session.owner_id, created.session.expires_at)
            repository = app.state.anonymous_session_repository
            pool = app.state.resource_admission.embedding

            async def execute():
                async with app.state.session_operations.register(identity) as operation:
                    async with pool.claim(identity.owner_id, operation.cancelled):
                        await repository._thread(native)
                        await operation.checkpoint()

            worker = asyncio.create_task(execute())
            assert await asyncio.to_thread(entered.wait, 3)
        assert repository._open and not events and pool.active.total() == 1
        assert not worker.done()
        with pytest.raises(RuntimeError, match="already has an application owner"):
            with private_runtime_lease(session_path.parent):
                pytest.fail("Shutdown released its exclusive lease while native work was live")
    finally:
        release.set()
        if worker is not None:
            outcome, = await asyncio.gather(worker, return_exceptions=True)
    assert isinstance(outcome, HTTPException) and outcome.status_code == 401
    await asyncio.wait_for(app.state.pending_storage_close, 3)
    assert not repository._open and events == ["database-closed"] and not pool.active
    with private_runtime_lease(session_path.parent):
        pass



@pytest.mark.parametrize("store", ["PDF", "vector"])
def test_restart_refuses_to_create_missing_charged_storage(fake_index, store):
    from fastapi.testclient import TestClient

    from app import main
    from test_anonymous_session_api import ORIGIN

    api, index = fake_index
    session, _ = create(api)
    identifier = add(api, session)
    assert index_post(api, session, identifier).status_code == 200
    target = index.pdfs.root if store == "PDF" else index.root
    detached = target.with_name("test-detached-storage")
    api.close()
    target.rename(detached)
    try:
        with pytest.raises(RuntimeError, match=f"Existing anonymous {store} storage is unavailable"):
            with TestClient(main.create_application(), base_url=ORIGIN):
                pytest.fail("Restart silently replaced unavailable charged storage")
        assert not target.exists()
        row = docrow(api, identifier)
        assert row["status"] == "ready" and row["index_units_charge"] == 1
    finally:
        detached.rename(target)
    with TestClient(main.create_application(), base_url=ORIGIN):
        assert docrow(api, identifier)["status"] == "ready"



async def test_native_join_preserves_owning_anyio_cancellation(tmp_path):
    from anyio import CancelScope, create_task_group

    from app.sessions.repository import SessionRepository

    repository = SessionRepository(tmp_path / "sessions.sqlite3")
    entered, release, finished = Event(), Event(), Event()

    def native():
        entered.set()
        assert release.wait(5)
        finished.set()

    async def scenario():
        with CancelScope() as scope:
            async with create_task_group() as tasks:
                async def disconnect():
                    assert await asyncio.to_thread(entered.wait, 3)
                    scope.cancel()

                tasks.start_soon(disconnect)
                await repository._thread(native)
                pytest.fail("Cancelled scoped work returned as a success")
        assert scope.cancelled_caught and finished.is_set()

    task = asyncio.create_task(scenario())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        await asyncio.sleep(0.02)
        assert not task.done()
    finally:
        release.set()
        await asyncio.wait_for(task, 5)
