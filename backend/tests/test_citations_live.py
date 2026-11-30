"""Citations checked against real MiniLM and Chroma on a synthetic PDF."""

from pathlib import Path

import chromadb
import pytest
from langchain_community.vectorstores.chroma import Chroma

from app.services import rag_service
from app.services.document_service import RetrievalDocument

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "eval_handbook.pdf"
DOC_ID = "111111111111111111111111"

PROBES = [
    ("Where is the DocMind headquarters located?", 1),
    ("How many vacation days do full-time employees get per year?", 2),
    ("Is multi-factor authentication required?", 3),
    ("What are the password length requirements?", 3),
    ("How many days per week may employees work remotely?", 4),
    ("What is the travel expense reimbursement cap?", 2),
]


@pytest.fixture(scope="module")
def vectorstore(tmp_path_factory):
    docs = rag_service.load_pdf(FIXTURE)
    assert len(docs) == 4
    chunks = rag_service.split_documents(docs)
    assert chunks
    client = chromadb.PersistentClient(path=str(tmp_path_factory.mktemp("chroma")))
    store = Chroma.from_documents(
        documents=chunks, embedding=rag_service.get_embeddings(), client=client, collection_name="eval_probe",
    )
    return store, client.get_collection("eval_probe")


def test_citations_use_same_ranked_text_distances_and_pages_as_existing_search(vectorstore):
    store, collection = vectorstore
    ready = {FIXTURE.name: RetrievalDocument(_id=DOC_ID, filename=FIXTURE.name, original_filename=FIXTURE.name)}
    ids = set(collection.get()["ids"])

    for question, page in PROBES:
        old = store.similarity_search_with_score(question, k=4, filter={"source": {"$in": list(ready)}})
        evidence = rag_service.retrieve_evidence(collection, question, ready, 4)
        assert evidence and evidence[0].page == page
        assert [item.rank for item in evidence] == list(range(1, len(evidence) + 1))
        assert [item.text for item in evidence] == [doc.page_content for doc, _ in old]
        assert [item.distance for item in evidence] == pytest.approx([distance for _, distance in old])
        assert all(item.chunk_id in ids for item in evidence)

        citation = evidence[0].citation()
        assert citation.document_id == DOC_ID and citation.file == FIXTURE.name
        assert citation.page == page and citation.score == evidence[0].distance
        assert citation.excerpt in " ".join(evidence[0].text.split())


def test_scores_are_genuine_distances(vectorstore):
    store, _ = vectorstore
    scored = store.similarity_search_with_score("headquarters San Francisco", k=4)
    scores = [float(s) for _, s in scored]
    assert len(set(scores)) > 1
    assert scores == sorted(scores)
    assert all(s == s and abs(s) != float("inf") for s in scores)
