"""Document lifecycle checks against disposable MongoDB and ChromaDB."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event

from bson import ObjectId
from chromadb.api.models.Collection import Collection
from fastapi import UploadFile
from PyPDF2 import PdfReader, PdfWriter
from PyPDF2.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject
import pytest

from app.core.exceptions import DocumentFailure
from app.services import llm_service
from app.services.document_service import DocumentService, _settings, document_service
from test_rag_pipeline import (
    API, FIXTURE, QUESTION, RecordingProvider, account, isolated_rag, messages, upload,
)


def _pdf_bytes(writer):
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _image_only_pdf():
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    page = writer.pages[0]
    image = DecodedStreamObject()
    image.set_data(b"\x00\x00\x00")
    props = {
        "/Type": NameObject("/XObject"), "/Subtype": NameObject("/Image"),
        "/Width": NumberObject(1), "/Height": NumberObject(1),
        "/ColorSpace": NameObject("/DeviceRGB"), "/BitsPerComponent": NumberObject(8),
    }
    image.update({NameObject(key): value for key, value in props.items()})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({NameObject("/Im0"): writer._add_object(image)}),
    })
    contents = DecodedStreamObject()
    contents.set_data(b"q 20 0 0 20 10 10 cm /Im0 Do Q")
    page[NameObject("/Contents")] = writer._add_object(contents)
    return _pdf_bytes(writer)


def _encrypted_pdf():
    writer = PdfWriter()
    writer.append_pages_from_reader(PdfReader(str(FIXTURE)))
    writer.encrypt("synthetic")
    return _pdf_bytes(writer)


def _post(http, headers, name, content):
    return http.post(API + "/documents/upload", headers=headers, files={
        "file": (name, content, "application/octet-stream"),
    })


def _body(doc):
    return API + "/documents/" + doc["id"]


@pytest.mark.parametrize(("name", "contents", "code"), [
    ("plain.txt", lambda: b"plain", "invalid_extension"),
    ("empty.pdf", lambda: b"", "empty_pdf"),
    ("zero-pages.pdf", lambda: _pdf_bytes(PdfWriter()), "empty_pdf"),
    ("imposter.pdf", lambda: b"fake-PDF", "invalid_pdf"),
    ("corrupt.pdf", lambda: b"%PDF-1.7\nbroken file", "invalid_pdf"),
    ("image.pdf", _image_only_pdf, "no_extractable_text"),
    ("locked.pdf", _encrypted_pdf, "encrypted_pdf"),
    ("../unsafe.pdf", lambda: FIXTURE.read_bytes(), "invalid_filename"),
    ("private\\unsafe.pdf", lambda: FIXTURE.read_bytes(), "invalid_filename"),
])
def test_invalid_pdf_has_safe_failure_and_leaves_no_pdf_or_record(isolated_rag, name, contents, code):
    http, mongo = isolated_rag
    headers, _ = account(http)
    user_id = http.get(API + "/auth/me", headers=headers).json()["id"]
    response = _post(http, headers, name, contents())
    assert response.status_code in (400, 422), response.text
    problem = response.json()["detail"]
    assert problem["code"] == code and problem["document_id"] is None
    assert "private" not in problem["message"]
    assert mongo.documents.count_documents({"user_id": user_id}) == 0
    assert not list((document_service.upload_dir / user_id).glob("*"))


def test_legacy_multipart_path_uses_only_a_safe_basename(isolated_rag):
    http, mongo = isolated_rag
    headers, _ = account(http)
    response = _post(http, headers, "C:\\private\\legacy.pdf", FIXTURE.read_bytes())
    assert response.status_code == 201, response.text
    doc = response.json()
    assert doc["original_filename"] == "legacy.pdf"
    saved = mongo.documents.find_one({"_id": ObjectId(doc["id"])})
    assert Path(saved["storage_path"]).parent == document_service.upload_dir.resolve() / doc["user_id"]
    assert Path(saved["storage_path"]).name != "legacy.pdf"


async def test_streamed_copy_stops_at_limit_and_removes_the_temporary_file(tmp_path, monkeypatch):
    svc = DocumentService()
    svc.upload_dir = tmp_path
    monkeypatch.setattr(_settings, "max_file_size_mb", 1)
    source = BytesIO(b"%PDF-" + b"x" * (3 * 1024 * 1024))
    upload_file = UploadFile(source, filename="large.pdf")
    with pytest.raises(DocumentFailure, match="per-file upload limit") as error:
        await svc.save_upload_file(upload_file, "test-owner")
    assert error.value.status_code == 413
    assert source.tell() == 1024 * 1024 + 1
    assert not list((tmp_path / "test-owner").glob("*"))


async def test_read_failure_cleans_up_the_staged_file(tmp_path):
    svc = DocumentService()
    svc.upload_dir = tmp_path

    class InterruptedFile(UploadFile):
        async def read(self, size=-1):
            if self.file.tell():
                raise OSError("synthetic failure")
            return await super().read(size)

    with pytest.raises(DocumentFailure, match="could not be saved"):
        await svc.save_upload_file(InterruptedFile(BytesIO(b"%PDF-"), filename="valid.pdf"), "owner")
    assert not list((tmp_path / "owner").glob("*"))


def test_mixed_batch_all_success_batch_and_selective_retry(isolated_rag):
    http, _ = isolated_rag
    headers, _ = account(http)
    endpoint = API + "/documents/upload-multi"
    data = FIXTURE.read_bytes()
    response = http.post(endpoint, headers=headers, files=[
        ("files", ("Holiday policy.pdf", data, "application/octet-stream")),
        ("files", ("Bad.pdf", b"fake", "application/pdf")),
        ("files", ("Offices.pdf", data, "application/pdf")),
    ])
    assert response.status_code == 207, response.text
    result = response.json()
    assert (result["succeeded"], result["failed"]) == (2, 1)
    outcomes = result["outcomes"]
    assert [o["original_filename"] for o in outcomes] == ["Holiday policy.pdf", "Bad.pdf", "Offices.pdf"]
    assert [(o["success"], o["status"]) for o in outcomes] == [(True, "ready"), (False, "rejected"), (True, "ready")]
    assert outcomes[1]["error_code"] == "invalid_pdf" and outcomes[1]["document_id"] is None
    assert _post(http, headers, "Bad.pdf", data).status_code == 201
    complete = http.post(endpoint, headers=headers, files=[
        ("files", ("Fourth.pdf", data, "application/pdf")), ("files", ("Fifth.pdf", data, "application/pdf")),
    ])
    assert complete.status_code == 201 and complete.json()["succeeded"] == 2
    results = http.get(API + "/documents/", headers=headers).json()["documents"]
    assert len(results) == 5 and all(doc["status"] == "ready" for doc in results)
    assert {outcomes[0]["document_id"], outcomes[2]["document_id"]}.issubset({doc["id"] for doc in results})


def test_request_limit_returns_413_without_creating_a_document(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    headers, _ = account(http)
    monkeypatch.setattr(_settings, "max_file_size_mb", 1)
    response = _post(http, headers, "oversized.pdf", b"%PDF-" + b"x" * (1024 * 1024))
    assert response.status_code == 413 and response.json()["detail"]["code"] == "file_too_large"
    assert not http.get(API + "/documents/", headers=headers).json()["documents"]


def _vectors(mongo, doc):
    from app.services.rag_service import get_user_collection

    row = mongo.documents.find_one({"_id": ObjectId(doc["id"])})
    collection = get_user_collection(row["user_id"])
    assert collection is not None
    return collection, {"source": row["filename"]}


def test_interrupted_index_excluded_and_reprocess_replaces_partial_vectors(isolated_rag, monkeypatch):
    http, mongo = isolated_rag
    headers, _ = account(http)
    original_upsert = Collection.upsert

    def interrupted(collection, **kwargs):
        original_upsert(collection, **kwargs)
        raise OSError("synthetic private path")

    with monkeypatch.context() as patch:
        patch.setattr(Collection, "upsert", interrupted)
        response = _post(http, headers, "Interrupted.pdf", FIXTURE.read_bytes())
    assert response.status_code == 503 and "private" not in response.text
    error = response.json()["detail"]
    assert error["code"] == "indexing_failed" and error["status"] == "error"
    doc_id = error["document_id"]
    path = API + "/documents/" + doc_id
    stored = http.get(path, headers=headers).json()
    assert stored["status"] == "error" and stored["chunk_count"] == 0
    assert http.post(API + "/query/q", headers=headers, json={"question": QUESTION}).status_code == 400

    collection, where = _vectors(mongo, {"id": doc_id})
    prior_ids = collection.get(where=where, include=[])["ids"]
    assert prior_ids
    # Recover a process interrupted before it could update the MongoDB status as well.
    mongo.documents.update_one({"_id": ObjectId(doc_id)}, {"$set": {"status": "processing"}})
    response = http.post(path + "/reprocess", headers=headers)
    assert response.status_code == 200 and response.json()["status"] == "ready"
    updated_ids = collection.get(where=where, include=[])["ids"]
    assert set(updated_ids) == set(prior_ids) and len(updated_ids) == 4
    assert http.post(path + "/reprocess", headers=headers).status_code == 200
    assert collection.get(where=where, include=[])["ids"] == updated_ids


def test_processing_claim_serializes_reprocess_and_delete(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    headers, _ = account(http)
    doc = upload(http, headers)
    started, release = Event(), Event()
    write_index = document_service._write_index

    def blocked(*args):
        started.set()
        assert release.wait(8)
        return write_index(*args)

    monkeypatch.setattr(document_service, "_write_index", blocked)
    path = _body(doc)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(http.post, path + "/reprocess", headers=headers)
        try:
            assert started.wait(5)
            assert http.get(path, headers=headers).json()["status"] == "processing"
            assert http.post(API + "/query/q", headers=headers, json={"question": QUESTION}).status_code == 400
            conflict = http.post(path + "/reprocess", headers=headers)
            assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "operation_active"
            assert http.delete(path, headers=headers).status_code == 409
        finally:
            release.set()
        assert first.result(timeout=8).status_code == 200
    assert http.get(path, headers=headers).json()["status"] == "ready"


@pytest.mark.parametrize("resource", ["index", "file"])
def test_cleanup_failure_is_retryable_and_never_reenables_retrieval(isolated_rag, monkeypatch, resource):
    http, mongo = isolated_rag
    headers, _ = account(http)
    doc = upload(http, headers)
    row = mongo.documents.find_one({"_id": ObjectId(doc["id"])})
    pdf = Path(row["storage_path"])
    collection, where = _vectors(mongo, doc)
    path = _body(doc)
    unlink = Path.unlink

    def hold_pdf(path, *args, **kwargs):
        if path == pdf:
            raise PermissionError("synthetic private path")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        if resource == "index":
            # A false-successful Chroma response must be detected by verification.
            patch.setattr(Collection, "delete", lambda *args, **kwargs: None)
        else:
            patch.setattr(Path, "unlink", hold_pdf)
        failed = http.delete(path, headers=headers)
    assert failed.status_code == 503 and "private" not in failed.text
    assert failed.json()["detail"]["code"] == "cleanup_failed"
    pending = http.get(path, headers=headers).json()
    assert pending["status"] == "deleting" and pending["error_code"] == "cleanup_failed"
    assert pdf.exists()
    assert bool(collection.get(where=where, include=[])["ids"]) is (resource == "index")
    assert http.post(path + "/reprocess", headers=headers).status_code == 409
    assert http.post(API + "/query/q", headers=headers, json={"question": QUESTION}).status_code == 400
    assert http.delete(path, headers=headers).status_code == 204
    assert not pdf.exists() and not collection.get(where=where, include=[])["ids"]
    assert http.delete(path, headers=headers).status_code == 404


def test_deletion_preserves_historical_citations_and_ownership(isolated_rag, monkeypatch):
    http, _ = isolated_rag
    owner, _ = account(http)
    other, _ = account(http)
    doc = upload(http, owner)
    monkeypatch.setattr(llm_service, "get_llm", lambda _: RecordingProvider())
    created = http.post(API + "/query/", headers=owner, json={"question": QUESTION})
    assert created.status_code == 200 and created.json()["sources"]
    chat_id = created.json()["chat_id"]
    snapshot = messages(http, owner, chat_id)[1]["sources"]
    path = _body(doc)
    assert http.delete(path, headers=other).status_code == 404
    assert http.post(path + "/reprocess", headers=other).status_code == 404
    assert http.delete(path, headers=owner).status_code == 204
    assert messages(http, owner, chat_id)[1]["sources"] == snapshot
    assert http.post(API + "/query/q", headers=owner, json={"question": QUESTION}).status_code == 400


def test_missing_stored_pdf_remains_excluded_and_can_be_deleted(isolated_rag):
    http, mongo = isolated_rag
    headers, _ = account(http)
    doc = upload(http, headers)
    row = mongo.documents.find_one({"_id": ObjectId(doc["id"])})
    Path(row["storage_path"]).unlink()
    path = _body(doc)
    failed = http.post(path + "/reprocess", headers=headers)
    assert failed.status_code == 422 and failed.json()["detail"]["code"] == "missing_pdf"
    assert http.get(path, headers=headers).json()["status"] == "error"
    assert http.post(API + "/query/q", headers=headers, json={"question": QUESTION}).status_code == 400
    assert http.delete(path, headers=headers).status_code == 204
