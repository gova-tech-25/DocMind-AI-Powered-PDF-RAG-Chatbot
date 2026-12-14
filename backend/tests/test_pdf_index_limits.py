"""Per-document admission limits against synthetic PDFs and real private indexes."""

import asyncio
import sys
from threading import Event

from fastapi import HTTPException
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, NumberObject
import pytest

from app.core.exceptions import DocumentFailure
from app.services.rag_service import pdf_documents, split_documents
from app.sessions.resources import ConversationRepository, SelectionRepository
from test_anonymous_session_api import api, create
from test_isolated_pdf_parser import parser
from test_session_documents import pdf_api
from test_session_vector_index import UNIT, add, collection, docrow, fake_index, index_api, index_post, owner, pdf


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux PDF worker")


def test_exact_pdf_limits_keep_trimmed_text_and_original_page_numbers(tmp_path):
    path = tmp_path / "synthetic.pdf"
    path.write_bytes(pdf("  alpha  ", "", "  two words  "))
    worker = parser(pdf_parser_max_pages=3, pdf_parser_max_page_characters=9,
                    pdf_parser_max_total_characters=14)
    pages, count = worker.extract(lambda: path.open("rb"))
    assert count == 3
    assert pages == [[0, "alpha"], [2, "two words"]]


def test_actual_page_tree_overrides_underreported_page_count(tmp_path):
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=100, height=100)
    writer.root_object["/Pages"][NameObject("/Count")] = NumberObject(1)
    path = tmp_path / "underreported.pdf"
    writer.write(path)
    assert PdfReader(path).root_object["/Pages"]["/Count"] == 1
    worker = parser(pdf_parser_max_pages=1)
    with pytest.raises(DocumentFailure) as exc:
        worker.extract(lambda: path.open("rb"))
    assert exc.value.code == "pdf_page_limit"


@pytest.mark.parametrize("target,limit,content,code", [
    ("max_pages", 1, pdf("one", "two"), "pdf_page_limit"),
    ("max_page_characters", 3, pdf("mark"), "pdf_page_text_limit"),
    ("max_total_characters", 5, pdf("one", "two"), "pdf_total_text_limit"),
    ("_max_chunks", 1, pdf("one", "two"), "pdf_chunk_limit"),
    ("max_pages", 1, b"%PDF-1.7\nsynthetic malformed content", "invalid_pdf"),
])
def test_reject_before_embedding_or_persisting_vectors(fake_index, monkeypatch, target, limit, content, code):
    api, index = fake_index
    session, _ = create(api)
    identifier = add(api, session, content)
    subject = index if target == "_max_chunks" else index._parser
    monkeypatch.setattr(subject, target, limit)

    def forbidden(*args, **kwargs):
        pytest.fail("A rejected PDF reached embedding")

    monkeypatch.setattr(index, "_embed", forbidden)
    rejected = index_post(api, session, identifier)
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == code
    assert "synthetic malformed content" not in rejected.text
    assert str(api.repo.path.parent) not in rejected.text
    row = docrow(api, identifier)
    assert (row["status"], row["page_count"], row["chunk_count"]) == ("error", 0, 0)
    assert not index._client.list_collections()


def test_exact_chunk_budget_matches_existing_chunks_and_remains_retrievable(fake_index, monkeypatch):
    api, index = fake_index
    session, token = create(api)
    first, last = "north " * 235, "south " * 220
    identifier = add(api, session, pdf(first, "", last))
    pages = pdf_documents([(0, first.strip()), (2, last.strip())], identifier)
    expected = split_documents(pages)
    monkeypatch.setattr(index, "_max_chunks", len(expected))
    initialized = index_post(api, session, identifier)
    assert initialized.status_code == 200
    assert (initialized.json()["page_count"], initialized.json()["chunk_count"]) == (3, len(expected))
    col = collection(api, index, token)
    payload = col.get(include=["documents", "metadatas"])
    indexed = sorted((meta["chunk"], text, meta["page"])
                     for text, meta in zip(payload["documents"], payload["metadatas"], strict=True))
    assert indexed == [(i, chunk.page_content, chunk.metadata["page"]) for i, chunk in enumerate(expected)]
    coordinator = api.app.state.session_operations

    async def verify():
        identity = await owner(api, token)
        chat = await ConversationRepository(api.repo, index.clock).create(identity, title="Boundary")
        await SelectionRepository(api.repo, index.clock).replace(identity, chat["id"], [identifier])
        async with coordinator.register(identity) as op:
            result = await index.probe(op, chat["id"], UNIT)
            assert {m["page"] for m in result["metadatas"][0]} == {0, 2}

    api.http.portal.call(verify)


@pytest.mark.parametrize("mode", ["ready", "partial"])
def test_rejected_retry_removes_only_the_targets_existing_vectors(fake_index, monkeypatch, mode):
    api, index = fake_index
    session, token = create(api)
    identifier = add(api, session, pdf("first", "second"))
    unrelated = add(api, session)
    assert index_post(api, session, identifier).status_code == 200
    assert index_post(api, session, unrelated).status_code == 200
    col = collection(api, index, token)
    if mode == "partial":
        payload = col.get(where={"document_id": identifier}, include=[])
        col.delete(ids=[payload["ids"][0]])
    identity = api.http.portal.call(owner, api, token)
    selections = SelectionRepository(api.repo, index.clock)
    chats = ConversationRepository(api.repo, index.clock)
    chat = api.http.portal.call(lambda: chats.create(identity, title="Preserved selection"))
    api.http.portal.call(selections.replace, identity, chat["id"], [identifier])
    with monkeypatch.context() as patch:
        patch.setattr(index, "_max_chunks", 1)
        assert index_post(api, session, identifier).json()["detail"]["code"] == "pdf_chunk_limit"
    assert not col.get(where={"document_id": identifier}, include=[])["ids"]
    assert len(col.get(where={"document_id": unrelated}, include=[])["ids"]) == 1

    async def probe():
        async with api.app.state.session_operations.register(identity) as operation:
            return await index.probe(operation, chat["id"], UNIT)

    with pytest.raises(HTTPException) as rejected:
        api.http.portal.call(probe)
    assert rejected.value.status_code == 404
    assert index_post(api, session, identifier).json()["status"] == "ready"
    assert api.http.portal.call(probe)["ids"][0]
    assert col.count() == 3


@pytest.mark.parametrize("event", ["task_cancellation", "revocation"])
def test_stopping_during_chunking_fences_index_writes(fake_index, monkeypatch, event):
    api, index = fake_index
    session, token = create(api)
    identifier = add(api, session)
    entered, release = Event(), Event()
    original = index._chunks

    def gated(pages, budget):
        result = original(pages, budget)
        entered.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(index, "_chunks", gated)

    async def exercise():
        identity = await owner(api, token)
        coordinator = api.app.state.session_operations

        async def work():
            async with coordinator.register(identity) as operation:
                return await index.index_document(operation, identifier)

        task = asyncio.create_task(work())
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            if event == "task_cancellation":
                task.cancel()
            else:
                await api.app.state.anonymous_sessions.revoke(token)
            release.set()
            if event == "task_cancellation":
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
            else:
                with pytest.raises(HTTPException) as error:
                    await asyncio.wait_for(task, 3)
                assert error.value.status_code == 401
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
        assert coordinator.active_count == 0

    api.http.portal.call(exercise)
    row = docrow(api, identifier)
    assert row["status"] == ("error" if event == "task_cancellation" else "processing")
    if event == "task_cancellation":
        assert row["text_charge"] == row["index_units_charge"] == 0
    assert not index._client.list_collections()
    if event == "task_cancellation":
        monkeypatch.setattr(index, "_chunks", original)
        assert index_post(api, session, identifier).json()["status"] == "ready"
