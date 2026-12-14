"""Real SQLite, PDF files and Chroma with deterministic fault injection."""

import asyncio
import hashlib
from io import BytesIO
from threading import Event

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from app.ownership import OwnerType, _issue_owner
from app.sessions.journal import CleanupJournal
from app.sessions.repository import SessionStoreUnavailable
from app.sessions.resources import ConversationRepository, SelectionRepository
from app.sessions.vector_index import BATCH, DIMENSIONS, FINGERPRINT, REVISION, IndexUnavailable, _identifiers
from test_anonymous_session_api import api, create, mutation_headers
from test_session_documents import BASE, pdf_api, rows, upload


UNIT = [1.0] + [0.0] * (DIMENSIONS - 1)


def pdf(*texts, encrypted=False, image_only=False):
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=612, height=792)
        if image_only:
            image = DecodedStreamObject()
            image.update({NameObject("/Type"): NameObject("/XObject"),
                          NameObject("/Subtype"): NameObject("/Image"),
                          NameObject("/Width"): NumberObject(1), NameObject("/Height"): NumberObject(1),
                          NameObject("/BitsPerComponent"): NumberObject(8),
                          NameObject("/ColorSpace"): NameObject("/DeviceGray")})
            image.set_data(b"\xff")
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/XObject"): DictionaryObject({NameObject("/Im"): writer._add_object(image)})})
            drawing = DecodedStreamObject()
            drawing.set_data(b"q 100 0 0 100 0 0 cm /Im Do Q")
            page[NameObject("/Contents")] = writer._add_object(drawing)
        elif text:
            font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                     NameObject("/Subtype"): NameObject("/Type1"),
                                     NameObject("/BaseFont"): NameObject("/Helvetica")})
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            content = DecodedStreamObject()
            content.set_data(b"BT /F1 12 Tf 10 700 Td (" + text.encode("ascii") + b") Tj ET")
            page[NameObject("/Contents")] = writer._add_object(content)
    if encrypted:
        writer.encrypt("synthetic")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture
def index_api(monkeypatch, request):
    from app import main
    monkeypatch.setattr(main._settings, "anonymous_index_enabled", True)
    api = request.getfixturevalue("pdf_api")
    return api, api.app.state.session_index


@pytest.fixture
def fake_index(index_api, monkeypatch):
    api, index = index_api
    monkeypatch.setattr(index, "_embed", lambda texts: [UNIT[:] for _ in texts])
    return api, index


def add(api, session, payload=None):
    result = upload(api, session, payload=pdf("Synthetic local document") if payload is None else payload)
    assert result.status_code == 201, result.text
    return result.json()["id"]


def index_post(api, session, identifier, **kwargs):
    return api.http.post(f"{BASE}/{identifier}/index", headers=mutation_headers(session), **kwargs)


async def owner(api, token):
    session = await api.app.state.anonymous_sessions.lookup_active(token)
    return _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)


def docrow(api, identifier):
    return next(row for row in rows(api) if row["id"] == identifier)


def collection(api, index, token):
    identity = api.http.portal.call(owner, api, token)
    return index._collection(index._scope(identity))


def test_actual_local_minilm_and_chroma(index_api):
    api, index = index_api
    session, token = create(api)
    identifier = add(api, session, pdf("Synthetic paper on local dense embeddings.", "",
                                      "Synthetic second readable page."))
    result = index_post(api, session, identifier)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "ready"
    assert (result.json()["page_count"], result.json()["chunk_count"]) == (3, 2)
    assert docrow(api, identifier)["index_version"] == FINGERPRINT
    col = collection(api, index, token)
    assert col.configuration["hnsw"]["space"] == "l2"
    assert REVISION in index._model.model_name
    got = col.get(include=["metadatas", "embeddings"])
    assert set(got["ids"]) == set(_identifiers(identifier, 2))
    assert {m["page"] for m in got["metadatas"]} == {0, 2}
    assert {m["owner_namespace"] for m in got["metadatas"]} == {col.name}
    assert {m["document_id"] for m in got["metadatas"]} == {identifier}
    for vector in got["embeddings"]:
        assert vector.shape == (DIMENSIONS,)
        assert float(vector @ vector) == pytest.approx(1.0, abs=.002)


def test_default_routes_keep_index_disabled(api):
    assert len(api.app.openapi()["paths"]) == 5
    assert not hasattr(api.app.state, "session_index")


@pytest.mark.parametrize("cause,code", [("missing",401),("expired",401),("revoked",401),("foreign",404),("csrf",403)])
def test_index_authorization(fake_index, cause, code):
    api, index = fake_index
    session, token = create(api)
    identifier = add(api, session)
    headers = mutation_headers(session, token)
    if cause == "missing":
        api.http.cookies.clear()
        headers.pop("Cookie")
    elif cause == "expired":
        api.clock.advance(3600)
    elif cause == "revoked":
        assert api.http.delete("/api/v1/session", headers=headers).status_code == 204
    elif cause == "foreign":
        api.http.cookies.clear()
        other, _ = create(api)
        headers = mutation_headers(other)
    else:
        headers.pop("X-DocMind-CSRF")
    assert api.http.post(f"{BASE}/{identifier}/index", headers=headers).status_code == code
    assert docrow(api, identifier)["index_version"] is None
    assert not index._client.list_collections()


@pytest.mark.parametrize("cause,expected", [
    ("empty", "empty_pdf"), ("encrypted", "encrypted_pdf"), ("scanned", "no_extractable_text"),
    ("malformed", "invalid_pdf"),
])
def test_approved_parser_errors_leave_ineligible_rows(fake_index, cause, expected):
    api, index = fake_index
    session, _ = create(api)
    payload = {"empty": pdf(), "encrypted": pdf("text", encrypted=True), "scanned": pdf("", image_only=True),
               "malformed": b"%PDF-1.4\ninvalid"}[cause]
    identifier = add(api, session, payload)
    result = index_post(api, session, identifier)
    assert result.json()["detail"]["code"] == expected
    row = docrow(api, identifier)
    assert (row["status"], row["failure"], row["chunk_count"]) == ("error", "parse", 0)
    assert row["index_version"] == FINGERPRINT and not index._client.list_collections()


def test_partial_pdf_cannot_be_indexed(fake_index):
    api, index = fake_index
    session, token = create(api)
    identity = api.http.portal.call(owner, api, token)
    async def draft():
        return await index.pdfs.documents.create(identity, filename="draft.pdf", file_size=0)
    row = api.http.portal.call(draft)
    assert index_post(api, session, row["id"]).status_code == 404
    assert not index._client.list_collections()


@pytest.mark.parametrize("fault", ["count","dimensions","normalization","nan","embed","collection","partial","metadata"])
def test_failed_index_can_retry_without_duplicates(fake_index, monkeypatch, fault):
    api, index = fake_index
    session, token = create(api)
    identifier = add(api, session, pdf("one page", "second page"))
    with monkeypatch.context() as patch:
        if fault in {"count","dimensions","normalization","nan","embed"}:
            def invalid(texts):
                if fault == "embed":
                    raise RuntimeError("synthetic")
                return {"count": [], "dimensions": [[1.0]] * len(texts),
                        "normalization": [[0.0]*DIMENSIONS] * len(texts),
                        "nan": [[float("nan")]+UNIT[1:]] * len(texts)}[fault]
            patch.setattr(index, "_embed", invalid)
        elif fault == "collection":
            def unavailable(*args, **kwargs):
                raise RuntimeError("synthetic")
            patch.setattr(index, "_collection", unavailable)
        elif fault == "partial":
            from chromadb.api.models.Collection import Collection
            real_upsert = Collection.upsert
            def partial(col, **kwargs):
                real_upsert(col, **{key: values[:1] for key, values in kwargs.items()})
                raise RuntimeError("synthetic")
            patch.setattr(Collection, "upsert", partial)
        else:
            state = index._state
            async def unavailable(*args, **kwargs):
                if kwargs.get("ready"):
                    raise SessionStoreUnavailable()
                return await state(*args, **kwargs)
            patch.setattr(index, "_state", unavailable)
        result = index_post(api, session, identifier)
        assert result.status_code == 503, result.text
    stuck = docrow(api, identifier)
    assert stuck["status"] == "error"
    assert stuck["chunk_count"] == 0 and stuck["index_version"] == FINGERPRINT
    assert stuck["text_charge"] == stuck["index_units_charge"] == 0
    if fault in {"partial", "metadata"}:
        assert collection(api,index,token).count() == 0
    assert index_post(api, session, identifier).json()["status"] == "ready"
    col = collection(api, index, token)
    assert set(col.get(include=[])["ids"]) == set(_identifiers(identifier, 2))
    assert index_post(api, session, identifier).json()["status"] == "ready"
    assert col.count() == 2


@pytest.mark.parametrize("corruption", ["missing","stale","fingerprint","namespace"])
def test_probe_denies_corruption_and_preserves_owner_selection(fake_index, corruption):
    api, index = fake_index
    session, token = create(api)
    identifier = add(api, session)
    unrelated = add(api, session)
    for item in (identifier, unrelated):
        assert index_post(api, session, item).status_code == 200
    identity = api.http.portal.call(owner, api, token)
    col = collection(api, index, token)
    expected = _identifiers(identifier, 1)[0]
    coordinator = api.app.state.session_operations

    async def use():
        chat = await ConversationRepository(api.repo, index.clock).create(identity, title="Test")
        selections = SelectionRepository(api.repo, index.clock)
        async with coordinator.register(identity) as op:
            with pytest.raises(HTTPException):
                await index.probe(op, chat["id"], UNIT)
            await selections.replace(identity, chat["id"], [identifier])
            assert (await index.probe(op, chat["id"], UNIT))["ids"] == [[expected]]
            if corruption == "missing":
                col.delete(ids=[expected])
            elif corruption == "stale":
                col.upsert(ids=["stale"], documents=["synthetic"], embeddings=[UNIT],
                           metadatas=[{"document_id":identifier,"owner_namespace":col.name}])
            elif corruption == "fingerprint":
                col.update(ids=[expected], metadatas=[{"index_version":"incompatible"}])
            else:
                col.modify(metadata={"owner_namespace": "wrong", "index_schema":1})
            with pytest.raises(IndexUnavailable):
                await index.probe(op, chat["id"], UNIT)
    api.http.portal.call(use)
    if corruption != "namespace":
        assert index_post(api, session, identifier).json()["status"] == "ready"
        assert col.count() == 2


def test_verified_vector_delete_retains_other_documents_and_obligation_on_failure(fake_index, monkeypatch):
    api, index = fake_index
    session, token = create(api)
    first, other = add(api, session), add(api, session)
    for identifier in (first, other):
        assert index_post(api, session, identifier).status_code == 200
    col = collection(api,index,token)
    path = f"{BASE}/{first}"
    with monkeypatch.context() as patch:
        def unavailable(*args):
            raise RuntimeError("synthetic database failure")
        patch.setattr(index, "_collection", unavailable)
        assert api.http.delete(path, headers=mutation_headers(session)).status_code == 503
    assert docrow(api, first)["status"] == "deleting"
    assert docrow(api, first)["index_version"] == FINGERPRINT and col.count() == 2
    for _ in range(2):
        assert api.http.delete(path, headers=mutation_headers(session)).status_code == 204
    assert col.get(include=[])["ids"] == _identifiers(other, 1)
    assert index_post(api, session, first).status_code == 404


def test_split_overlap_order_and_bounded_batches(fake_index, monkeypatch):
    api, index = fake_index
    session, token = create(api)
    observed = []
    def embed(texts):
        observed.append(len(texts))
        return [UNIT[:] for _ in texts]
    monkeypatch.setattr(index,"_embed",embed)
    identifier = add(api, session, pdf("a"*1900, *["page text"]*(BATCH+1)))
    result = index_post(api, session, identifier)
    assert result.status_code == 200, result.text
    assert observed[0] == BATCH and 0 < observed[-1] < BATCH
    col = collection(api,index,token)
    payload = col.get(include=["documents","metadatas"])
    first_page = sorted((m["chunk"], text) for m,text in zip(payload["metadatas"], payload["documents"])
                        if m["page"] == 0)
    assert [len(text) for _,text in first_page] == [1000, 1000, 300]
    assert [i for i,_ in first_page] == [0,1,2]


@pytest.mark.parametrize("event", ["expiry","revoke","renew","insert-revoke"])
def test_registered_index_fences_terminal_or_concurrent_operations(fake_index, monkeypatch, event):
    api, index = fake_index
    session, token = create(api)
    target = add(api, session)
    # Generate a separate stripe so this checks the global slot, rather than
    # occasionally exercising the intended bounded stripe collision behavior.
    target_stripe = hashlib.sha256(target.encode()).digest()[0]
    for _ in range(16):
        other = add(api, session)
        if hashlib.sha256(other.encode()).digest()[0] != target_stripe:
            break
    else:
        pytest.fail("Could not allocate an independent test stripe")
    held, release = Event(), Event()
    coordinator = api.app.state.session_operations
    service = api.app.state.anonymous_sessions
    if event == "expiry":
        original = index._extract
        async def extract(row, operation, disconnect):
            result = await original(row, operation, disconnect)
            held.set()
            assert await asyncio.to_thread(release.wait, 5)
            return result
        monkeypatch.setattr(index,"_extract",extract)
    elif event == "insert-revoke":
        from chromadb.api.models.Collection import Collection
        original = Collection.upsert
        def insert(col, **kwargs):
            original(col, **kwargs)
            held.set()
            assert release.wait(5)
        monkeypatch.setattr(Collection,"upsert",insert)
    else:
        def embed(texts):
            held.set()
            assert release.wait(5)
            return [UNIT[:] for _ in texts]
        monkeypatch.setattr(index,"_embed",embed)

    async def exercise():
        identity = await owner(api,token)
        async def work(identifier):
            async with coordinator.register(identity) as op:
                return await index.index_document(op, identifier)
        task = asyncio.create_task(work(target))
        try:
            assert await asyncio.to_thread(held.wait,5)
            if event == "expiry":
                api.clock.advance(3600)
            elif event in {"revoke","insert-revoke"}:
                await service.revoke(token)
                journal = CleanupJournal(api.repo,index.clock)
                claim = await journal.claim()
                assert not await coordinator.cancel_and_drain(identity.owner_id,timeout=.01)
                assert not await journal.complete(claim,no_stores=True)
            else:
                api.clock.advance(3599)
                assert await service.renew_for_activity(token)
                api.clock.advance(1)
                with pytest.raises(HTTPException) as duplicate:
                    await work(target)
                assert duplicate.value.status_code == 409
                with pytest.raises(HTTPException) as busy:
                    await work(other)
                assert busy.value.status_code == 503
                async with coordinator.register(identity) as op:
                    with pytest.raises(HTTPException) as deletion:
                        await index.pdfs.delete(op,target,vector_cleanup=index.delete_vectors)
                    assert deletion.value.status_code == 409
        finally:
            release.set()
            result, = await asyncio.gather(task,return_exceptions=True)
        assert coordinator.active_count == 0
        if event == "renew":
            assert result["status"] == "ready"
        else:
            assert isinstance(result,HTTPException) and result.status_code == 401
            assert docrow(api,target)["status"] == "processing"
            assert docrow(api,target)["index_version"] == FINGERPRINT
            if event == "insert-revoke":
                col = index._client.get_collection(namespace_for_test, embedding_function=None)
                assert col.get(include=[])["ids"] == _identifiers(target,1)

    namespace_for_test = index._scope(api.http.portal.call(owner,api,token))
    api.http.portal.call(exercise)


def test_account_sentinel_and_other_owner_survive_real_vector_operations(fake_index, tmp_path):
    import chromadb
    from app.database import get_user_collection_name

    api, index = fake_index
    account_root = tmp_path / "account-chroma"
    account = chromadb.PersistentClient(path=str(account_root))
    sentinel = account.create_collection(get_user_collection_name("fixture-account"), embedding_function=None)
    sentinel.add(ids=["account-sentinel"], embeddings=[UNIT])
    try:
        a, raw_a = create(api)
        id_a = add(api,a)
        api.http.cookies.clear()
        b, raw_b = create(api)
        id_b = add(api,b)
        assert index_post(api,b,id_b).status_code == 200
        b_collection = collection(api,index,raw_b)
        assert index_post(api,b,id_a).status_code == 404
        assert api.http.delete(f"{BASE}/{id_a}",headers=mutation_headers(b)).status_code == 404
        api.http.cookies.clear()
        headers = mutation_headers(a,raw_a)
        assert api.http.post(f"{BASE}/{id_a}/index",headers=headers,
                             json={"collection":b_collection.name,"owner_id":"fixture-account"}).status_code == 200
        a_collection = collection(api,index,raw_a)
        assert len({a_collection.name,b_collection.name,sentinel.name}) == 3
        assert index.root != account_root
        assert a_collection.get(include=[])["ids"] == _identifiers(id_a,1)
        assert api.http.delete(f"{BASE}/{id_a}",headers=headers).status_code == 204
        assert not a_collection.count()
        assert b_collection.get(include=[])["ids"] == _identifiers(id_b,1)
        assert sentinel.get(include=[])["ids"] == ["account-sentinel"]
    finally:
        account.close()


def test_interrupted_index_survives_chroma_reopen_then_retries(fake_index, monkeypatch):
    api, index = fake_index
    session, token = create(api)
    identifier = add(api,session)
    real_state = index._state
    async def lost_commit(*args, **kwargs):
        if kwargs.get("ready"):
            raise SessionStoreUnavailable()
        return await real_state(*args, **kwargs)
    remove = index._remove

    def unavailable_cleanup(col, scope, document_id):
        if col.get(where={"document_id": document_id}, include=[])["ids"]:
            raise OSError("synthetic vector cleanup outage")
        remove(col, scope, document_id)

    with monkeypatch.context() as patch:
        patch.setattr(index, "_state", lost_commit)
        patch.setattr(index, "_remove", unavailable_cleanup)
        failed = index_post(api, session, identifier)
        assert failed.status_code == 503 and failed.json()["detail"]["code"] == "vector_cleanup_pending"
    api.http.portal.call(index.close)
    async def reopen():
        await index.pdfs._io(index.initialize)
    api.http.portal.call(reopen)
    interrupted = docrow(api, identifier)
    assert interrupted["status"] == "error" and interrupted["index_units_charge"] == 1
    assert collection(api,index,token).get(include=[])["ids"] == _identifiers(identifier,1)
    assert index_post(api,session,identifier).json()["status"] == "ready"
    assert collection(api,index,token).count() == 1
    # An absent collection can be recreated and a verified absence can be
    # cleaned; other errors are covered by the deletion-failure regression.
    col = collection(api,index,token)
    index._client.delete_collection(col.name)
    assert collection(api,index,token) is None
    assert api.http.delete(f"{BASE}/{identifier}",headers=mutation_headers(session)).status_code == 204
