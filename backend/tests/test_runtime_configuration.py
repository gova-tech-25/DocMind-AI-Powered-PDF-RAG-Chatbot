"""Runtime consolidation contracts for startup, configuration and storage."""

import asyncio
from pathlib import Path

import pytest
from pydantic import ValidationError

from app import main
from app.config import Settings
from app.sessions.cleanup import VectorCleanup
from app.sessions.pdf_storage import SessionPDFStorage
from app.sessions.repository import SessionRepository
from app.sessions.service import AnonymousSessionService
from app.sessions.vector_index import SessionVectorIndex


def test_retired_environment_keys_are_ignored(monkeypatch, tmp_path):
    keys = (
        "APP_NAME", "RETRIEVAL_K", "ALGORITHM", "ACCESS_TOKEN_EXPIRE_MINUTES",
        "REFRESH_TOKEN_EXPIRE_DAYS", "WS_ALLOWED_ORIGINS", "WS_ALLOW_INSECURE_LOCAL",
        "WS_TICKET_TTL_SECONDS", "MONGODB_URI", "MONGODB_DB", "REDIS_URL",
    )
    for key in keys:
        monkeypatch.setenv(key, "invalid-obsolete-value")
    settings = Settings(_env_file=None, anonymous_session_db_path=str(tmp_path / "private/session.sqlite3"))
    assert set(settings.model_fields_set).isdisjoint(key.lower() for key in keys)
    assert set(type(settings).model_fields).isdisjoint(key.lower() for key in keys)
    assert settings.anonymous_session_inactivity_seconds == 3600
    assert not settings.anonymous_generation_enabled


@pytest.mark.parametrize("field,value", [
    ("secret_key", "sensitive-test-key"),
    ("anonymous_session_allowed_origins", ["https://local.test/private-test-path"]),
])
def test_invalid_security_settings_hide_input(tmp_path, field, value):
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, anonymous_session_db_path=str(tmp_path / "private/session.sqlite3"),
                 **{field: value})
    assert field in str(error.value)
    assert (value if isinstance(value, str) else value[0]) not in str(error.value)


@pytest.mark.parametrize("flag,error", [
    ("anonymous_index_enabled", "Anonymous indexing requires private anonymous PDF storage"),
    ("anonymous_conversations_enabled", "Anonymous conversations require private anonymous PDF storage"),
    ("anonymous_query_enabled", "Anonymous queries require conversations and private indexing"),
    ("anonymous_generation_enabled", "Anonymous generation requires anonymous queries"),
])
def test_factory_rejects_incomplete_feature_profiles(monkeypatch, flag, error):
    monkeypatch.setattr(main._settings, flag, True)
    with pytest.raises(RuntimeError, match=error):
        main.create_application()


@pytest.mark.parametrize("override", [False, True])
def test_temporary_paths_follow_the_repository(tmp_path, override):
    path = tmp_path / "private/sessions.sqlite3"
    custom = tmp_path / "custom-pdfs"
    settings = Settings(_env_file=None, anonymous_session_db_path=str(path),
                        anonymous_pdf_root=str(custom) if override else None)
    repo = SessionRepository(Path(settings.anonymous_session_db_path))
    service = AnonymousSessionService(repo, inactivity_seconds=settings.anonymous_session_inactivity_seconds)
    pdfs = SessionPDFStorage(settings, repo, service)
    index = SessionVectorIndex(pdfs, settings)
    assert pdfs.root == (custom if override else path.parent / "pdfs")
    assert index.root == VectorCleanup(pdfs, index).root == path.parent / "vectors"


async def test_shutdown_releases_independent_resources_when_lifecycle_stop_raises(monkeypatch, tmp_path):
    events = []
    started = asyncio.Event()
    real_stop = main.SessionLifecycle.stop

    async def init_database():
        events.append("chroma-open")

    async def close_database():
        events.append("chroma-close")

    async def warmup(app):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            events.append("warmup-cancelled")

    async def stop(lifecycle):
        await real_stop(lifecycle)
        raise RuntimeError("synthetic shutdown failure")

    monkeypatch.setattr(main._settings, "anonymous_session_db_path", str(tmp_path / "private/sessions.sqlite3"))
    monkeypatch.setattr(main, "warm_prompt_templates", lambda: None)
    monkeypatch.setattr(main, "init_database", init_database)
    monkeypatch.setattr(main, "close_database", close_database)
    monkeypatch.setattr(main, "_warm_embeddings", warmup)
    monkeypatch.setattr(main.SessionLifecycle, "stop", stop)
    app = main.create_application()

    with pytest.raises(RuntimeError, match="synthetic shutdown failure"):
        async with main.lifespan(app):
            await asyncio.wait_for(started.wait(), timeout=5)

    assert events == ["chroma-open", "warmup-cancelled", "chroma-close"]
    assert not app.state.anonymous_session_repository._open


async def test_startup_failure_releases_partially_initialized_vector_store(monkeypatch, tmp_path):
    events = []

    def init_vector(index):
        events.append("vector-init")
        raise OSError("private synthetic path detail")

    async def close_vector(index):
        events.append("vector-close")

    async def close_database():
        events.append("chroma-close")

    for flag in ("anonymous_pdf_enabled", "anonymous_index_enabled"):
        monkeypatch.setattr(main._settings, flag, True)
    monkeypatch.setattr(main._settings, "anonymous_session_db_path", str(tmp_path / "private/sessions.sqlite3"))
    monkeypatch.setattr(main, "warm_prompt_templates", lambda: None)
    monkeypatch.setattr(main, "close_database", close_database)
    monkeypatch.setattr(SessionVectorIndex, "initialize", init_vector)
    monkeypatch.setattr(SessionVectorIndex, "close", close_vector)
    app = main.create_application()

    with pytest.raises(RuntimeError, match="^Anonymous vector storage unavailable$"):
        async with main.lifespan(app):
            pytest.fail("A partially initialized vector store must prevent startup")

    assert events == ["vector-init", "vector-close", "chroma-close"]
    assert not app.state.anonymous_session_repository._open
