"""Real filesystem and SQLite exercised through the anonymous document routes."""

import asyncio
import sqlite3
from threading import Event

import pytest
from fastapi import HTTPException

from app.sessions.journal import CleanupJournal
from app.sessions.repository import SessionStoreUnavailable
from test_anonymous_session_api import api, create, mutation_headers


BASE = "/api/v1/session/documents"
PDF = b"%PDF-1.4\nsynthetic storage fixture\n%%EOF\n"


@pytest.fixture
def pdf_api(monkeypatch, request):
    from app import main
    monkeypatch.setattr(main._settings, "anonymous_pdf_enabled", True)
    return request.getfixturevalue("api")


def upload(api, created, *, name="sample.pdf", payload=PDF, headers=None):
    return api.http.post(BASE + "/upload", files={"file": (name, payload, "application/octet-stream")},
                         headers=mutation_headers(created) if headers is None else headers)


def files(api):
    return sorted(p for p in api.app.state.session_pdfs.root.rglob("*") if p.is_file())


def rows(api):
    with sqlite3.connect(api.repo.path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM temporary_documents ORDER BY id")]


def raw_upload(api, headers, event):
    async def run():
        sent = []

        async def send(message):
            sent.append(message)

        path = BASE + "/upload"
        await api.app({"type": "http", "asgi": {"version": "3.0"}, "method": "POST",
                       "scheme": "https", "path": path, "raw_path": path.encode(),
                       "query_string": b"", "headers": [(b"host", b"testserver")] +
                       [(k.lower().encode(), v.encode()) for k, v in headers.items()],
                       "server": ("testserver", 443), "client": ("127.0.0.1", 123)}, event, send)
        return sent[0]["status"]
    return api.http.portal.call(run)


def test_opt_in_listing_pdf_and_deletion(pdf_api):
    api = pdf_api
    paths = api.app.openapi()["paths"]
    assert len(paths) == 10
    assert "application/pdf" in paths[BASE + "/{identifier}/content"]["get"]["responses"]["200"]["content"]
    created, _ = create(api)
    result = upload(api, created, name="Résumé.pdf")
    assert result.status_code == 201, result.text
    doc = result.json()
    assert doc["status"] == "processing" and doc["file_size"] == len(PDF)
    assert doc["filename"] == "Résumé.pdf" and "owner_id" not in doc and "storage_ref" not in doc
    assert len(files(api)) == 1 and files(api)[0].name == doc["id"] + ".pdf"
    assert files(api)[0].read_bytes() == PDF
    path = BASE + "/" + doc["id"]
    assert api.http.get(BASE).json() == [doc]
    assert api.http.get(path).json() == doc
    response = api.http.get(path + "/content", headers={"Range": "bytes=0-1"})
    assert response.status_code == 200 and response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"].startswith("attachment; filename=download.pdf;")
    assert "R%C3%A9sum%C3%A9.pdf" in response.headers["content-disposition"]
    assert response.headers["accept-ranges"] == "none"
    assert api.http.get("/api/v1/session").json() == created.json()
    for _ in range(2):
        assert api.http.delete(path, headers=mutation_headers(created)).status_code == 204
    assert api.http.get(path + "/content").status_code == 404
    assert rows(api)[0]["status"] == "deleting" and not files(api)


@pytest.mark.parametrize("condition,status", [
    ("missing", 401), ("expired", 401), ("revoked", 401), ("csrf", 403),
    ("origin", 403), ("bearer", 400), ("ambiguous", 400),
    ("declared", 413), ("framing", 400), ("type", 415),
])
def test_invalid_upload_headers_do_not_read_body(pdf_api, condition, status):
    api = pdf_api
    created, credential = create(api)
    headers = mutation_headers(created, credential)
    if condition == "missing":
        headers.pop("Cookie")
    if condition == "expired":
        api.clock.advance(3600)
    if condition == "revoked":
        api.http.delete("/api/v1/session", headers=mutation_headers(created))
    if condition == "csrf":
        headers.pop("X-DocMind-CSRF")
    if condition == "origin":
        headers["Origin"] = "https://other.test"
    if condition == "bearer":
        headers["Authorization"] = "Bearer synthetic-account"
    if condition == "ambiguous":
        headers["Cookie"] += "; " + headers["Cookie"]
    headers["Content-Type"] = "multipart/form-data; boundary=boundary"
    headers["Content-Length"] = "1"
    if condition == "declared":
        headers["Content-Length"] = str(api.settings.single_upload_body_bytes + 1)
    if condition == "framing":
        headers["Content-Length"] = "-1"
    if condition == "type":
        headers["Content-Type"] = "text/plain"

    async def receive():
        pytest.fail("A rejected upload read its body")
    assert raw_upload(api, headers, receive) == status
    assert not rows(api) and not files(api)


@pytest.mark.parametrize("condition,status", [
    ("stream-limit", 413), ("truncated", 400), ("disconnect", 400), ("capacity", 503),
])
def test_streamed_body_and_shared_admission(pdf_api, monkeypatch, condition, status):
    from contextlib import ExitStack

    api = pdf_api
    monkeypatch.setattr(api.settings, "single_upload_body_bytes", 1024)
    created, credential = create(api)
    headers = mutation_headers(created, credential)
    headers.update({"Content-Type": "multipart/form-data; boundary=boundary",
                    "Transfer-Encoding": "chunked"})
    body = (b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="sample.pdf"\r\n'
            b'Content-Type: application/pdf\r\n\r\n' + PDF)
    reads = 0

    async def receive():
        nonlocal reads
        reads += 1
        if condition == "capacity":
            pytest.fail("shared admission exhaustion should reject without reading")
        if condition == "disconnect" and reads > 1:
            return {"type": "http.disconnect"}
        if condition == "stream-limit" and reads > 1:
            return {"type": "http.request", "body": bytes(1024), "more_body": False}
        return {"type": "http.request", "body": body, "more_body": condition != "truncated"}

    with ExitStack() as admitted:
        if condition == "capacity":
            for _ in range(api.settings.upload_max_concurrent):
                admitted.enter_context(api.app.state.upload_admission.claim())
        assert raw_upload(api, headers, receive) == status
    assert not rows(api) and not files(api)


@pytest.mark.parametrize("name,payload,status", [
    ("sample.pdf", b"", 400), ("sample.txt", PDF, 415),
    ("sample.pdf", b"not a PDF", 400), ("../sample.pdf", PDF, 400),
    ("evil\u202e.pdf", PDF, 400), ("sample.pdf", b"%PDF-" + bytes(1024 * 1024), 413),
])
def test_pdf_validation_rejects_before_storage(pdf_api, monkeypatch, name, payload, status):
    monkeypatch.setattr(pdf_api.settings, "max_file_size_mb", 1)
    session, _ = create(pdf_api)
    assert upload(pdf_api, session, name=name, payload=payload).status_code == status
    assert not rows(pdf_api) and not files(pdf_api)


def test_upload_batch_isolated_duplicate_names_and_file_limits(pdf_api, monkeypatch):
    api = pdf_api
    created, _ = create(api)
    batch = [("files", ("same.pdf", PDF, "application/pdf")),
             ("files", ("bad.pdf", b"bad", "application/pdf")),
             ("files", ("same.pdf", PDF + b"2", "application/pdf"))]
    response = api.http.post(BASE + "/upload-multi", files=batch, headers=mutation_headers(created))
    assert response.status_code == 200
    first, failure, last = response.json()
    assert failure == {"document": None, "error": "invalid_pdf"}
    assert first["document"]["id"] != last["document"]["id"]
    assert {p.read_bytes() for p in files(api)} == {PDF, PDF + b"2"}
    monkeypatch.setattr(api.settings, "upload_max_files", 1)
    assert api.http.post(BASE + "/upload-multi", files=batch, headers=mutation_headers(created)).status_code == 400
    assert len(rows(api)) == 2
    page = api.http.get(BASE + "?limit=1").json()
    tail = api.http.get(BASE + "?limit=1&after=" + page[0]["id"]).json()
    assert page[0]["id"] < tail[0]["id"]
    assert api.http.get(BASE + "?limit=101").status_code == 422


def test_owner_isolation_and_terminal_content(pdf_api):
    api = pdf_api
    one, first = create(api)
    document = upload(api, one).json()
    path = BASE + "/" + document["id"]
    api.http.cookies.clear()
    two, second = create(api)
    assert upload(api, two).status_code == 201
    assert len({p.parent for p in files(api)}) == 2
    assert len(api.http.get(BASE).json()) == 1
    assert api.http.get(path).status_code == api.http.get(path + "/content").status_code == 404
    assert api.http.delete(path, headers=mutation_headers(two)).status_code == 404
    assert api.http.delete("/api/v1/session", headers=mutation_headers(two)).status_code == 204
    own = next(row["id"] for row in rows(api) if row["id"] != document["id"])
    assert api.http.get(f"{BASE}/{own}/content", headers={"Cookie": " __Host-docmind_session=" + second}).status_code == 401
    api.clock.advance(3600)
    assert api.http.get(path + "/content", headers={"Cookie": "__Host-docmind_session=" + first}).status_code == 401


def test_symlink_targets_never_read_or_write_external_files(pdf_api, tmp_path):
    api = pdf_api
    created, _ = create(api)
    doc = upload(api, created).json()
    path = files(api)[0]
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(PDF)
    path.unlink()
    path.symlink_to(outside)
    assert api.http.get(BASE + "/" + doc["id"] + "/content").status_code == 404
    directory = path.parent
    path.unlink()
    directory.rmdir()
    directory.symlink_to(tmp_path, target_is_directory=True)
    assert upload(api, created).status_code == 503
    assert outside.read_bytes() == PDF
    assert not list(tmp_path.glob("doc_*.pdf"))


@pytest.mark.parametrize("stage", ["write", "publish", "metadata"])
def test_durable_obligation_and_startup_reconciliation(pdf_api, monkeypatch, stage):
    api = pdf_api
    session, _ = create(api)
    storage = api.app.state.session_pdfs
    real_chunk = storage._chunk
    def observe(row, suffix, data, *, start=False):
        if start:
            assert rows(api)[0]["status"] == "uploading"
        if stage == "write":
            raise OSError("synthetic write failure")
        return real_chunk(row, suffix, data, start=start)
    def unverified(*args):
        raise OSError("synthetic cleanup outage")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "_remove", unverified)
        patch.setattr(storage, "_chunk", observe)
        if stage == "publish":
            def broken(row):
                raise OSError("synthetic publication failure")
            patch.setattr(storage, "_publish", broken)
        if stage == "metadata":
            from app.sessions.operations import SessionOperation
            async def unavailable(*args):
                raise SessionStoreUnavailable()
            patch.setattr(SessionOperation, "sqlite_write", unavailable)
        assert upload(api, session).status_code == 503
    draft = rows(api)[0]
    assert draft["status"] == "uploading" and draft["file_size"] == 0
    assert api.http.get(BASE + "/" + draft["id"] + "/content").status_code == 404
    assert draft["quota_document"] == 1 and draft["pdf_bytes_charge"] == len(PDF)
    assert {file.suffix for file in files(api)} == {
        "write": set(), "publish": {".part"}, "metadata": {".pdf"},
    }[stage]
    async def restart_storage():
        from app.sessions.pdf_storage import SessionPDFStorage
        from app.sessions.repository import SessionRepository
        restarted = SessionRepository(api.repo.path)
        await restarted.initialize()
        try:
            await SessionPDFStorage(api.settings, restarted, api.app.state.anonymous_sessions).initialize()
        finally:
            await restarted.close()
    api.http.portal.call(restart_storage)
    draft = rows(api)[0]
    assert draft["status"] == "error" and not files(api)
    assert draft["quota_document"] == draft["pdf_bytes_charge"] == 0


def test_delete_failure_preserves_retry_metadata(pdf_api, monkeypatch):
    api = pdf_api
    created, _ = create(api)
    doc = upload(api, created).json()
    storage = api.app.state.session_pdfs
    path = BASE + "/" + doc["id"]
    def blocked(*args):
        raise PermissionError("synthetic unlink failure")
    with monkeypatch.context() as patch:
        patch.setattr(storage, "_remove", blocked)
        assert api.http.delete(path, headers=mutation_headers(created)).status_code == 503
    assert rows(api)[0]["status"] == "deleting" and len(files(api)) == 1
    assert api.http.get(path + "/content").status_code == 404
    assert api.http.delete(path, headers=mutation_headers(created)).status_code == 204
    assert not files(api)


@pytest.mark.parametrize("event", ["expiry", "revoke", "renew", "cancel", "cancel-write"])
def test_upload_while_session_changes(pdf_api, monkeypatch, event):
    api = pdf_api
    created, raw = create(api)
    storage = api.app.state.session_pdfs
    service = api.app.state.anonymous_sessions
    coordinator = api.app.state.session_operations
    held, resume = Event(), Event()
    real_publish = storage._publish
    real_chunk = storage._chunk

    def publish(row):
        real_publish(row)
        held.set()
        assert resume.wait(5)

    def chunk(row, suffix, data, *, start=False):
        real_chunk(row, suffix, data, start=start)
        if start:
            held.set()
            assert resume.wait(5)

    if event == "cancel-write":
        monkeypatch.setattr(storage, "_chunk", chunk)
    else:
        monkeypatch.setattr(storage, "_publish", publish)
    async def exercise():
        from types import SimpleNamespace
        from app.ownership import OwnerType, _issue_owner
        from io import BytesIO
        session = await service.lookup_active(raw)
        owner = _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)
        source = BytesIO(PDF)
        async def read(size):
            return source.read(size)
        async def write():
            async with coordinator.register(owner) as operation:
                return await storage.save(operation, SimpleNamespace(filename="sample.pdf", size=len(PDF), read=read))
        task = asyncio.create_task(write())
        try:
            assert await asyncio.to_thread(held.wait, 5)
            draft = rows(api)[0]
            if event == "expiry":
                api.clock.advance(3600)
            elif event == "revoke":
                await service.revoke(raw)
                claim = await CleanupJournal(api.repo, lambda: api.clock()).claim()
                assert not await coordinator.cancel_and_drain(owner.owner_id, timeout=.01)
                assert not await CleanupJournal(api.repo, lambda: api.clock()).complete(claim, no_stores=True)
            elif event == "renew":
                api.clock.advance(3599)
                assert await service.renew_for_activity(raw)
                api.clock.advance(1)
                async with coordinator.register(owner) as operation:
                    with pytest.raises(HTTPException) as busy:
                        await storage.delete(operation, draft["id"])
                    assert busy.value.status_code == 409
            else:
                task.cancel()
                await asyncio.sleep(0)
                assert coordinator.active_count == 1 and not task.done()
        finally:
            resume.set()
            result, = await asyncio.gather(task, return_exceptions=True)
        assert coordinator.active_count == 0
        if event == "renew":
            assert result["status"] == "processing"
            assert (await service.lookup_active(raw)).last_activity_at < api.clock()
        elif event in {"cancel", "cancel-write"}:
            assert isinstance(result, asyncio.CancelledError)
        else:
            assert isinstance(result, HTTPException) and result.status_code == 401

    api.http.portal.call(exercise)
    if event in {"cancel", "cancel-write"}:
        draft = rows(api)[0]
        assert draft["status"] == "error" and not files(api)
        assert draft["quota_document"] == draft["pdf_bytes_charge"] == 0
    elif event in {"expiry", "revoke"}:
        draft = rows(api)[0]
        assert draft["status"] == "uploading" and draft["pdf_bytes_charge"] == len(PDF)
        assert all(p.suffix == ".pdf" for p in files(api))
        api.http.portal.call(storage.recover_interrupted)
        assert not files(api) and rows(api)[0]["status"] == "error"
        assert rows(api)[0]["pdf_bytes_charge"] == 0


def test_routes_disabled_by_default(api):
    assert BASE not in api.app.openapi()["paths"]


def test_withdrawal_removes_actual_selection(pdf_api):
    from app.ownership import OwnerType, _issue_owner
    from app.sessions.resources import ConversationRepository, SelectionRepository

    api = pdf_api
    created, raw = create(api)
    document = upload(api, created).json()
    service = api.app.state.anonymous_sessions
    clock = lambda: api.clock()
    selections = SelectionRepository(api.repo, clock)

    async def select():
        session = await service.lookup_active(raw)
        owner = _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)
        chat = await ConversationRepository(api.repo, clock).create(owner, title="Synthetic selection")
        await selections.replace(owner, chat["id"], [document["id"]])
        with pytest.raises(HTTPException) as error:
            await selections.get(owner, chat["id"], for_retrieval=True)
        assert error.value.status_code == 404
        return owner, chat["id"]

    owner, chat = api.http.portal.call(select)
    assert api.http.delete(BASE + "/" + document["id"], headers=mutation_headers(created)).status_code == 204
    assert api.http.portal.call(selections.get, owner, chat) == ()
    assert not files(api)
