"""Regression tests for the session's bug fixes. All run without MongoDB/Redis."""

import io
import subprocess
import sys
from pathlib import Path
from threading import get_ident

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent


# --- Startup: list env parsing (comma-separated .env vs JSON docker-compose) ---

def test_cors_origins_comma_separated(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("SECRET_KEY", "s" * 40)
    monkeypatch.setenv("CORS_ORIGINS", "http://a,http://b")
    assert Settings().cors_origins == ["http://a", "http://b"]


def test_cors_origins_json(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("SECRET_KEY", "s" * 40)
    monkeypatch.setenv("CORS_ORIGINS", '["http://a","http://b"]')
    assert Settings().cors_origins == ["http://a", "http://b"]


def test_allowed_extensions_comma_separated(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("SECRET_KEY", "s" * 40)
    monkeypatch.setenv("ALLOWED_EXTENSIONS", ".pdf,.txt")
    assert Settings().allowed_extensions == [".pdf", ".txt"]


@pytest.mark.parametrize("placeholder", [
    "please-change-this-super-secret-key-32",
    "your-super-secret-key-min-32-chars",
    "your-very-secure-production-secret-key-here",
])
def test_shipped_signing_key_placeholders_are_rejected(placeholder):
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError) as exc:
        Settings(secret_key=placeholder)
    assert "Set SECRET_KEY to a unique signing key" in str(exc.value)
    assert placeholder not in str(exc.value)


async def test_private_uploads_and_logs_are_not_served(tmp_path, monkeypatch):
    import httpx

    from app import main

    monkeypatch.chdir(tmp_path)
    for directory, name in (("uploads", "private.pdf"), ("logs", "app.log")):
        folder = tmp_path / directory
        folder.mkdir()
        (folder / name).write_text("PRIVATE TEST CONTENT")
    monkeypatch.setattr(main._settings, "upload_dir", str(tmp_path / "uploads"))

    transport = httpx.ASGITransport(app=main.create_application())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for path in ("/uploads/private.pdf", "/logs/app.log"):
            response = await client.get(path)
            assert response.status_code == 404
            assert "PRIVATE TEST CONTENT" not in response.text


async def test_readiness_errors_hide_internal_paths(monkeypatch):
    import httpx

    from app.api.v1.health import health
    from app.main import app

    def unavailable():
        raise RuntimeError("private/internal/storage")

    monkeypatch.setattr(health, "get_mongo_client", unavailable)
    monkeypatch.setattr(health, "get_chroma_client", unavailable)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health/ready")
    assert response.json()["details"]["mongodb"] == "unavailable"
    assert response.json()["details"]["chromadb"] == "unavailable"
    assert "private/internal/storage" not in response.text


async def test_unhandled_error_hides_internal_paths_in_debug_mode(monkeypatch):
    import httpx

    from app import main

    monkeypatch.setattr(main._settings, "debug", True)
    app = main.create_application()

    @app.get("/test-unhandled-error")
    async def fail():
        raise RuntimeError("private/internal/storage")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/test-unhandled-error")
    assert response.status_code == 500
    assert "private/internal/storage" not in response.text


def test_retrieval_excludes_stale_and_unready_vectors(tmp_path, monkeypatch):
    import chromadb
    from chromadb.api.models.Collection import Collection
    from langchain_core.embeddings import FakeEmbeddings

    from app.services import rag_service
    from app.services.document_service import RetrievalDocument

    embeddings = FakeEmbeddings(size=8)
    collection = chromadb.PersistentClient(path=str(tmp_path)).create_collection(
        "authz_scope", embedding_function=None,
    )
    texts = ["retained text", "deleted text", "processing text", "foreign text"]
    collection.add(
        ids=["ready-chunk", "deleted", "processing", "foreign"],
        documents=texts,
        metadatas=[{"source": key, "page": 0} for key in (
            "ready.pdf", "deleted.pdf", "processing.pdf", "foreign.pdf",
        )],
        embeddings=embeddings.embed_documents(texts),
    )
    monkeypatch.setattr(rag_service, "get_embeddings", lambda: embeddings)
    ready = {"ready.pdf": RetrievalDocument(
        _id="111111111111111111111111", filename="ready.pdf", original_filename="public.pdf",
    )}

    matches = rag_service.retrieve_evidence(collection, "text", ready, 3)
    assert [(item.chunk_id, item.text, item.filename, item.page) for item in matches] == [
        ("ready-chunk", "retained text", "public.pdf", 1),
    ]
    citation = matches[0].citation()
    assert citation.excerpt == "retained text"
    assert citation.document_id == "111111111111111111111111"

    attempts = 0

    def fail_search(self, *args, **kwargs):
        nonlocal attempts
        attempts += 1
        raise RuntimeError("private search details")

    monkeypatch.setattr(Collection, "query", fail_search)
    with pytest.raises(rag_service.EvidenceUnavailable, match="temporarily unavailable"):
        rag_service.retrieve_evidence(collection, "text", ready, 3)
    assert attempts == 1
    assert rag_service.retrieve_evidence(collection, "text", {}, 3) == []
    assert attempts == 1


async def test_lifespan_db_failure_raises_runtime(monkeypatch):
    from app import main as main_mod

    async def boom():
        raise ConnectionError("mongo down")

    monkeypatch.setattr(main_mod, "init_database", boom)
    with pytest.raises(RuntimeError):
        async with main_mod.lifespan(main_mod.app):
            pass  # pragma: no cover


async def test_lifespan_warms_prompt_templates_before_serving(monkeypatch):
    from app import main as main_mod

    event_loop_thread = get_ident()
    warmup_threads = []

    async def noop(*args):
        pass

    def record_warmup():
        warmup_threads.append(get_ident())

    monkeypatch.setattr(main_mod, "warm_prompt_templates", record_warmup)
    monkeypatch.setattr(main_mod, "init_database", noop)
    monkeypatch.setattr(main_mod, "close_database", noop)
    monkeypatch.setattr(main_mod, "_warm_embeddings", noop)

    async with main_mod.lifespan(main_mod.create_application()):
        assert len(warmup_threads) == 1
        assert warmup_threads[0] != event_loop_thread


# --- Uploads: None filename + extension checked before disk write ---

def _upload(filename):
    from fastapi import UploadFile

    return UploadFile(file=io.BytesIO(b"%PDF-1.4 fake"), filename=filename)


async def test_save_rejects_none_filename_without_crash(tmp_path):
    from app.services.document_service import DocumentService

    svc = DocumentService()
    svc.upload_dir = tmp_path
    with pytest.raises(ValueError):
        await svc.save_upload_file(_upload(None), "user1")
    assert list(tmp_path.iterdir()) == []


async def test_save_rejects_bad_extension_before_write(tmp_path):
    from app.services.document_service import DocumentService

    svc = DocumentService()
    svc.upload_dir = tmp_path
    with pytest.raises(ValueError):
        await svc.save_upload_file(_upload("evil.exe"), "user1")
    # cheap reject: nothing touched on disk
    assert list(tmp_path.iterdir()) == []


# --- Citations: honest chunk_id / page / filename / score / excerpt ---

def test_citation_prefers_original_filename():
    from app.models import Message

    citation, = Message.read_embedded_citations({"filename": "uuid9.pdf", "original_filename": "report.pdf", "page": 3})
    assert (citation.file, citation.page) == ("report.pdf", 3)


def test_legacy_citation_with_only_a_stored_filename_exposes_no_path():
    from app.models import Message

    citation, = Message.read_embedded_citations({"source": "private/uuid9.pdf", "page": 1})
    assert (citation.file, citation.page) == ("uuid9.pdf", 1)


def test_retrieval_does_not_guess_a_page_or_fabricate_a_score(monkeypatch):
    from types import SimpleNamespace

    from app.services import rag_service
    from app.services.document_service import RetrievalDocument

    collection = SimpleNamespace(query=lambda **_: {
        "ids": [["invalid", "stable-chunk-id"]],
        "documents": [["unknown page", "same text"]],
        "metadatas": [[{"source": "x.pdf", "page": None}, {"source": "x.pdf", "page": 0}]],
        "distances": [[0.5, None]],
    })
    monkeypatch.setattr(rag_service, "get_embeddings", lambda: SimpleNamespace(embed_query=lambda _: [1.0]))
    ready = {"x.pdf": RetrievalDocument(_id="111111111111111111111111", filename="x.pdf", original_filename="report.pdf")}
    hit, = rag_service.retrieve_evidence(collection, "question", ready, 2)
    citation = hit.citation()
    assert (citation.file, citation.page, citation.rank) == ("report.pdf", 1, 2)
    assert citation.chunk_id == "stable-chunk-id"
    assert citation.score is None
    assert citation.excerpt == "same text"


# --- Ownership/auth: malformed IDs return None (401/404 downstream, never 500) ---

async def test_get_chat_malformed_id_returns_none():
    from types import SimpleNamespace

    from app.services.chat_service import chat_service

    user = SimpleNamespace(id="000000000000000000000000")
    assert await chat_service.get_chat("not-an-objectid", user) is None


async def test_get_user_by_id_malformed_returns_none():
    from app.services import auth_service

    assert await auth_service.get_user_by_id("!!!") is None


async def test_get_document_malformed_id_returns_none():
    from types import SimpleNamespace

    from app.services.document_service import document_service

    user = SimpleNamespace(id="000000000000000000000000")
    assert await document_service.get_document("!!!", user) is None


# --- Lazy package: importing app.services or one light service must not
#     pull the model stack (langchain/chromadb/torch). HEAD's eager
#     `from app.services.rag_service import ...` in __init__.py pulled all of
#     it on any `import app.services.auth_service`.

HEAVY_CHECK = (
    "heavy = sorted(m for m in sys.modules if m.split('.')[0].startswith("
    "('torch', 'transformers', 'sentence_transformers', 'langchain', 'chromadb')));"
)

_BASH_ENV = dict(__import__("os").environ, SECRET_KEY="s" * 40)


def _import_heavy(import_stmt, extra=""):
    """Run import_stmt in a fresh interpreter; return the heavy modules loaded."""
    r = subprocess.run(
        [sys.executable, "-W", "ignore", "-c",
         f"import sys; {import_stmt}; {HEAVY_CHECK} {extra} print(heavy)"],
        capture_output=True, text=True, cwd=str(BACKEND_DIR),
        env=_BASH_ENV, timeout=180)
    assert r.returncode == 0, r.stderr[-2000:]
    return eval(r.stdout.strip(), {})


def test_package_import_is_light():
    # HEAD's eager __init__ pulled langchain+chromadb here.
    assert _import_heavy("import app.services") == []


def test_light_service_import_is_light():
    # The point: auth routes import this without paying for the model stack.
    assert _import_heavy("import app.services.auth_service") == []


# --- Vectorstore: missing collection -> None (not a 500) ---
# chromadb 1.x raises NotFoundError on get_collection; catching only
# ValueError 500'd every first upload per user.

def test_load_missing_collection_returns_none(tmp_path, monkeypatch):
    import app.database as db_mod
    from app.services.rag_service import load_user_vectorstore

    monkeypatch.setattr(db_mod, "_chroma_client", None)
    monkeypatch.setattr(db_mod._settings, "chroma_persist_dir", str(tmp_path))
    assert load_user_vectorstore("fresh-user-xyz", embeddings=None) is None


def test_delete_missing_collection_does_not_raise(tmp_path, monkeypatch):
    import app.database as db_mod
    from app.services.rag_service import delete_user_vectorstore

    monkeypatch.setattr(db_mod, "_chroma_client", None)
    monkeypatch.setattr(db_mod._settings, "chroma_persist_dir", str(tmp_path))
    delete_user_vectorstore("fresh-user-xyz")  # must not raise


def test_heavy_service_import_still_works_and_stays_off_torch():
    # Direct singleton imports and package module exports must resolve consistently.
    out = _import_heavy(
        "from app.services import chat_service, document_service, llm_service, rag_service, get_embeddings, answer_question",
        "assert hasattr(chat_service.chat_service, 'create_chat');"
        "assert hasattr(document_service.document_service, 'upload_and_process');"
        "assert llm_service.__name__.endswith('llm_service');"
        "assert rag_service.__name__.endswith('rag_service');"
        "assert get_embeddings is rag_service.get_embeddings;"
        "assert answer_question is llm_service.answer_question;"
        "heavy = [m for m in heavy if m.startswith(('torch', 'sentence_transformers'))];",
    )
    assert out == [], out
