"""Parser migration contracts, using small synthetic PDFs and isolated storage."""

from io import BytesIO
from types import SimpleNamespace

from pypdf import PdfReader, PdfWriter
import pytest

from app.core.exceptions import DocumentFailure
from app.services import rag_service
from app.core.retrieval_types import RetrievalDocument
from test_anonymous_session_api import api, create
from test_rag_pipeline import _pdf
from test_session_documents import files, pdf_api
from test_session_vector_index import add, docrow, fake_index, index_api, index_post, pdf


def _document(*pages, password=None):
    writer = PdfWriter()
    for text in pages:
        source = pdf("", image_only=True) if text is None else _pdf(text)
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
    documents, count = rag_service.read_pdf_pages(path)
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
        rag_service.read_pdf_pages(path)
    assert error.value.code == "encrypted_pdf"
    assert "Private synthetic text" not in error.value.message


@pytest.mark.parametrize("contents,code", [
    (None, "empty_pdf"),
    (b"%PDF-1.7\nSynthetic malformed contents", "invalid_pdf"),
    ("scanned", "no_extractable_text"),
])
def test_parser_failures_leave_no_index_or_staged_file(fake_index, contents, code):
    api, index = fake_index
    session, _ = create(api)
    data = pdf() if contents is None else pdf("", image_only=True) if contents == "scanned" else contents
    identifier = add(api, session, data)
    response = index_post(api, session, identifier)
    assert response.json()["detail"]["code"] == code
    assert "Synthetic malformed contents" not in response.text
    assert str(api.repo.path.parent) not in response.text
    assert docrow(api, identifier)["status"] == "error"
    assert not index._client.list_collections()
    assert all(path.suffix != ".part" for path in files(api))
