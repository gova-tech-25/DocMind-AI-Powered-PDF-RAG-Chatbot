"""Exercise bounded admission without exhausting a host resource."""

import asyncio
from pathlib import Path
import sys
from tempfile import gettempdir
from threading import Event

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from app.core.resource_admission import AdmissionPool, DiskAdmission, ResourceOverload
from app.sessions.repository import SessionRepository
from app.sessions.resources import DocumentRepository
from test_anonymous_session_api import ORIGIN, api, create, mutation_headers
from test_isolated_pdf_parser import assert_reaped, fault
from test_session_documents import BASE, PDF, files, pdf_api, rows, upload
from test_session_query import events, indexed_conversations, query_api, select, send, setup, synthetic_query
from test_session_vector_index import add, docrow, fake_index, index_api, index_post, owner, pdf


async def test_queue_is_bounded_and_skips_an_owner_already_using_its_share():
    pool = AdmissionPool("index", 2, 1, 2, 2)
    claimed = asyncio.Queue()
    release = {owner: asyncio.Event() for owner in "ABC"}
    revoked = asyncio.Event()

    async def use(owner, stop=None):
        async with pool.claim(owner, stop):
            await claimed.put(owner)
            await release[owner].wait()

    first = asyncio.create_task(use("A"))
    second = asyncio.create_task(use("B"))
    assert {await claimed.get(), await claimed.get()} == {"A", "B"}
    queued_a = asyncio.create_task(use("A", revoked))
    queued_c = asyncio.create_task(use("C"))
    await asyncio.sleep(0)
    try:
        with pytest.raises(ResourceOverload) as full:
            async with pool.claim("D"):
                pytest.fail("Full queue admitted a third waiter")
        assert full.value.status_code == 503 and full.value.headers["Retry-After"] == "1"
        release["B"].set()
        assert await asyncio.wait_for(claimed.get(), 1) == "C"
        assert pool.active == {"A": 1, "C": 1}
        revoked.set()
        with pytest.raises(HTTPException) as denied:
            await queued_a
        assert denied.value.status_code == 401
        assert not pool._pending
    finally:
        for gate in release.values():
            gate.set()
        await asyncio.gather(first, second, queued_a, queued_c, return_exceptions=True)
    assert not pool.active


async def test_timed_out_and_cancelled_waiters_release_queue_space():
    pool = AdmissionPool("embedding", 1, 1, 1, 0.05)
    async with pool.claim("running"):
        async def waiting():
            async with pool.claim("waiter"):
                pytest.fail("A waiting embedding ran prematurely")
        task = asyncio.create_task(waiting())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(ResourceOverload) as timed_out:
            await waiting()
        assert timed_out.value.detail["code"] == "embedding_capacity"
        assert not pool._pending and pool.active == {"running": 1}
    async with pool.claim("success"):
        assert pool.active == {"success": 1}
    assert not pool.active


def test_disk_reservations_overlap_by_device_and_release(monkeypatch):
    disk = DiskAdmission(10)
    monkeypatch.setattr(disk, "_filesystem", lambda p: (1 if p != "other" else 2, 30))
    with disk.reserve("spool", 13):
        with pytest.raises(ResourceOverload) as blocked:
            with disk.reserve("pdf", 8):
                pytest.fail("In-flight spool bytes were omitted")
        assert blocked.value.detail["code"] == "storage_capacity"
        with disk.reserve("pdf", 7), disk.reserve("other", 20):
            pass
    with disk.reserve("pdf", 20):
        pass
    assert not disk._reserved


def test_cap_on_live_sessions_releases_on_expiry(api, monkeypatch):
    monkeypatch.setattr(api.settings, "global_max_active_sessions", 1)
    _, token = create(api)
    api.http.cookies.clear()
    full = api.http.post("/api/v1/session", headers={"Origin": ORIGIN})
    assert full.status_code == 503 and full.headers["Retry-After"] == "60"
    assert full.json()["detail"]["code"] == "session_capacity"
    api.clock.advance(3600)
    assert create(api)[1] != token


@pytest.mark.skipif(sys.platform != "linux", reason="Linux private filesystem")
@pytest.mark.parametrize("capacity,env,limit", [
    ("document", "global_max_documents", 1),
    ("pdf_bytes", "global_max_pdf_bytes", len(PDF)),
])
def test_global_reservation_race_across_owners_and_connections(pdf_api, monkeypatch, capacity, env, limit):
    api = pdf_api
    monkeypatch.setattr(api.settings, env, limit)
    _, token_a = create(api)
    api.http.cookies.clear()
    _, token_b = create(api)

    async def race():
        a, b = await owner(api, token_a), await owner(api, token_b)
        second = SessionRepository(api.repo.path)
        await second.initialize()
        try:
            async def draft(repository, identity):
                return await DocumentRepository(repository, api.clock).create(
                    identity, filename="pending.pdf", file_size=0, settings=api.settings, upload_size=len(PDF))
            results = await asyncio.gather(draft(api.repo, a), draft(second, b), return_exceptions=True)
        finally:
            await second.close()
        errors = [outcome for outcome in results if isinstance(outcome, ResourceOverload)]
        assert len(errors) == 1 and errors[0].detail["code"] == f"global_{capacity}_capacity"
        assert sum(isinstance(result, dict) for result in results) == 1

    api.http.portal.call(race)
    assert len(rows(api)) == 1 and not files(api)


@pytest.mark.parametrize("resource", ["chunk", "vector"])
def test_global_index_budget_across_distinct_sessions(fake_index, monkeypatch, resource):
    api, _ = fake_index
    monkeypatch.setattr(api.settings, f"global_max_{resource}s", 1)
    first, _ = create(api)
    doc_a = add(api, first, pdf("first owner"))
    assert index_post(api, first, doc_a).status_code == 200
    api.http.cookies.clear()
    second, _ = create(api)
    doc_b = add(api, second, pdf("second owner"))
    full = index_post(api, second, doc_b)
    assert full.status_code == 503 and full.headers["Retry-After"] == "1"
    assert full.json()["detail"]["code"] == f"global_{resource}_capacity"
    assert docrow(api, doc_b)["index_units_charge"] == 0
    assert index_post(api, second, doc_a).status_code == 404


@pytest.mark.parametrize("store", ["spool", "pdf", "sqlite", "chroma"])
def test_low_disk_admission_keeps_cleanup_and_readiness_available(fake_index, monkeypatch, store):
    api, index = fake_index
    session, _ = create(api)
    existing = add(api, session, pdf("stored"))
    if store == "chroma":
        assert index_post(api, session, existing).status_code == 200
    storage = api.app.state.session_pdfs
    disk = api.app.state.resource_admission.disk
    low = {"spool": Path(gettempdir()), "pdf": storage.root, "sqlite": api.repo.path.parent, "chroma": index.root}[store]
    actual = disk._filesystem

    def probe(path):
        device, free = actual(path)
        return (device, disk.minimum_free - 1) if Path(path) == low else (device, free)

    monkeypatch.setattr(disk, "_filesystem", probe)
    response = index_post(api, session, existing) if store == "chroma" else upload(api, session, payload=PDF)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "storage_capacity"
    assert response.headers["Retry-After"] == "1"
    assert str(low) not in response.text
    assert api.http.get("/health").status_code == 200
    if store == "chroma":
        assert docrow(api, existing)["status"] == "ready"
    assert api.http.delete(f"{BASE}/{existing}", headers=mutation_headers(session)).status_code == 204
    assert not files(api)
    assert not disk._reserved


def test_revoked_stalled_upload_joins_and_releases_admission(pdf_api):
    api = pdf_api
    session, token = create(api)
    admission = api.app.state.upload_admission
    disk = api.app.state.resource_admission.disk
    boundary = "admission-boundary"
    payload = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"x.pdf\"\r\n\r\n").encode() + PDF

    async def exercise():
        headers = {**mutation_headers(session, token), "Content-Type": f"multipart/form-data; boundary={boundary}"}
        scope = {"type": "http", "http_version": "1.1", "method": "POST", "path": BASE+"/upload",
                 "raw_path": (BASE+"/upload").encode(), "root_path": "", "scheme": "https", "query_string": b"",
                 "headers": [(k.lower().encode(),v.encode()) for k,v in headers.items()],
                 "server": ("testserver", 443), "client": ("127.0.0.1", 1234)}
        stalled = asyncio.Event()
        replies = []
        first = True

        async def receive():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": payload, "more_body": True}
            stalled.set()
            await asyncio.Event().wait()

        async def send_frame(frame):
            replies.append(frame)

        request = asyncio.create_task(api.app(scope, receive, send_frame))
        await asyncio.wait_for(stalled.wait(), 3)
        assert admission._owners and disk._reserved
        await api.app.state.anonymous_sessions.revoke(token)
        await asyncio.wait_for(request, 3)
        assert replies[0]["status"] == 401
        assert not admission._owners and not disk._reserved
        assert api.app.state.session_operations.active_count == 0

    api.http.portal.call(exercise)
    assert not files(api) and not rows(api)


def test_parser_timeout_and_worker_failure_release_permits(fake_index, tmp_path, monkeypatch):
    api, index = fake_index
    session, _ = create(api)
    identifier = add(api, session, pdf("retry"))
    for mode, code, status in [("sleep", "pdf_parser_timeout", 422), ("crash", "pdf_parser_unavailable", 503)]:
        pid_file = tmp_path / f"{mode}.pid"
        with monkeypatch.context() as patch:
            patch.setattr(index._parser, "timeout", 1)
            fault(patch, index._parser, pid_file, mode)
            response = index_post(api, session, identifier)
            assert response.status_code == status and response.json()["detail"]["code"] == code
            assert_reaped(pid_file)
        assert not index.admission.parser.active
        assert not index.admission.index.active
        assert not index.admission.disk._reserved
    assert index_post(api, session, identifier).status_code == 200


def test_cancelled_embedding_holds_execution_permit_until_worker_returns(fake_index, monkeypatch):
    api, index = fake_index
    first, token_a = create(api)
    target = add(api, first, pdf("blocking embed"))
    api.http.cookies.clear()
    second, token_b = create(api)
    sibling = add(api, second, pdf("queued embed"))
    monkeypatch.setattr(index.admission.index, "running", 2)
    monkeypatch.setattr(index.admission.embedding, "timeout", 0.1)
    entered, release = Event(), Event()
    real = index._embed

    def embedding(texts):
        if "blocking embed" in texts:
            entered.set()
            assert release.wait(8)
        return real(texts)

    monkeypatch.setattr(index, "_embed", embedding)

    async def exercise():
        coordinator = api.app.state.session_operations

        async def work(token, identifier):
            async with coordinator.register(await owner(api, token)) as operation:
                return await index.index_document(operation, identifier)

        first_task = asyncio.create_task(work(token_a, target))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            first_task.cancel()
            with pytest.raises(ResourceOverload) as blocked:
                await asyncio.wait_for(work(token_b, sibling), 5)
            assert blocked.value.detail["code"] == "embedding_capacity"
            assert index.admission.embedding.active.total() == 1 and not first_task.done()
        finally:
            release.set()
            await asyncio.gather(first_task, return_exceptions=True)
        assert not index.admission.embedding.active
        assert (await work(token_b, sibling))["status"] == "ready"

    api.http.portal.call(exercise)


def test_sse_low_sqlite_disk_returns_retry_guidance_then_recovers(synthetic_query, monkeypatch):
    api, index = synthetic_query
    session, _, root, document = setup(api)
    select(api, session, root, document)
    disk = index.admission.disk
    device, _ = disk._filesystem(api.repo.path.parent)
    with monkeypatch.context() as patch:
        patch.setattr(disk, "_filesystem", lambda _: (device, disk.minimum_free - 1))
        frames = events(send(api, session, root))
        assert frames[-1]["code"] == "storage_capacity"
        assert frames[-1]["retry_after_seconds"] == 1
        assert not index.admission.query.active and not index.admission.embedding.active
        assert api.http.get("/health").status_code == 200
    assert events(send(api, session, root))[-1]["type"] == "complete"


@pytest.mark.skipif(sys.platform != "linux", reason="Linux private directory lease")
def test_second_application_cannot_share_private_storage_then_can_restart(pdf_api):
    from app import main

    session, token = create(pdf_api)
    with pytest.raises(RuntimeError, match="already has an application owner"):
        with TestClient(main.create_application(), base_url=ORIGIN):
            pytest.fail("Duplicate application entered its lifespan")
    pdf_api.close()
    with TestClient(main.create_application(), base_url=ORIGIN) as restarted:
        restarted.app.state.anonymous_sessions.clock = pdf_api.clock
        assert restarted.get("/api/v1/session",
                             headers={"Cookie": mutation_headers(session, token)["Cookie"]}).status_code == 200
