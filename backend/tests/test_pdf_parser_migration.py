"""Parser migration contracts, using small synthetic PDFs and isolated storage."""

from io import BytesIO
from types import SimpleNamespace

from fastapi import UploadFile
from pypdf import PdfReader, PdfWriter
import pytest

from app.core.exceptions import DocumentFailure
from app.services import rag_service
from app.services.document_service import DocumentService, RetrievalDocument
from test_document_lifecycle import _image_only_pdf
from test_rag_pipeline import _pdf


def _document(*pages, password=None):
    writer = PdfWriter()
    for text in pages:
        source = _image_only_pdf() if text is None else _pdf(text)
        writer.append(PdfReader(BytesIO(source)))
    if password is not None:
        writer.encrypt(password)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize("pages, indexes", [
    (("First page",), [0]),
    (("First page", "Second page"), [0, 1]),
    ((None, "Second page", None, "Fourth page"), [1, 3]),
    (("Repeated text", "Repeated text"), [0, 1]),
])
def test_extraction_preserves_original_pages_and_citations(tmp_path, monkeypatch, pages, indexes):
    path = tmp_path / "synthetic.pdf"
    path.write_bytes(_document(*pages))
    documents, count = DocumentService._extract(path)
    assert count == len(pages)
    assert [d.metadata for d in documents] == [{"source": path.name, "page": i} for i in indexes]
    assert [d.page_content for d in documents] == [pages[i] for i in indexes]
    chunks = rag_service.split_documents(documents)
    monkeypatch.setattr(rag_service, "get_embeddings", lambda: SimpleNamespace(embed_query=lambda _: [1.0]))

    class Collection:
        def query(self, **kwargs):
            assert kwargs["where"] == {"source": {"$in": [path.name]}}
            return {"ids": [[str(i) for i in indexes]], "documents": [[d.page_content for d in chunks]],
                    "metadatas": [[d.metadata for d in chunks]], "distances": [[0.1] * len(chunks)]}

    ready = {path.name: RetrievalDocument(_id="111111111111111111111111", filename=path.name,
                                        original_filename="Original policy.pdf")}
    evidence = rag_service.retrieve_evidence(Collection(), "policy", ready, len(chunks))
    assert [e.citation().page for e in evidence] == [i + 1 for i in indexes]
    assert all(e.citation().file == "Original policy.pdf" for e in evidence)


@pytest.mark.parametrize("password", ["Synthetic-password", ""])
def test_encrypted_pdf_is_rejected_even_with_empty_password(tmp_path, password):
    path = tmp_path / "encrypted.pdf"
    path.write_bytes(_document("Private synthetic text", password=password))
    with pytest.raises(DocumentFailure) as error:
        DocumentService._extract(path)
    assert error.value.code == "encrypted_pdf"
    assert "Private synthetic text" not in error.value.message


@pytest.mark.parametrize("contents, code", [
    (b"", "empty_pdf"),
    (b"%PDF-1.7\nSynthetic malformed contents", "invalid_pdf"),
    (None, "no_extractable_text"),
])
async def test_extraction_failure_removes_saved_pdf_before_insertion(tmp_path, contents, code):
    service = DocumentService()
    service.upload_dir = tmp_path
    data = _image_only_pdf() if contents is None else contents
    upload = UploadFile(BytesIO(data), filename="synthetic.pdf")
    try:
        with pytest.raises(DocumentFailure) as error:
            await service.upload_and_process(upload, SimpleNamespace(id="synthetic-owner"))
        assert error.value.code == code
        assert "Synthetic malformed contents" not in error.value.message
        assert str(tmp_path) not in error.value.message
        assert not list(tmp_path.rglob("*.pdf"))
        assert not list(tmp_path.rglob("*.part"))
    finally:
        await upload.close()
