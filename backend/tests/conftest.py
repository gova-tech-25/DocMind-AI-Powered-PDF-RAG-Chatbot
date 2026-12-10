"""Shared pytest fixtures and environment setup."""

import os
import pathlib

import pytest

os.environ.setdefault("SECRET_KEY", "a" * 64)
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")

# The FastAPI app mounts static directories at import time; ensure they exist.
for _dir in ("uploads", "logs"):
    pathlib.Path(_dir).mkdir(exist_ok=True)


@pytest.fixture(scope="session", autouse=True)
def isolated_anonymous_session_storage(tmp_path_factory):
    """Existing application fixtures must never open the developer's session DB."""
    from app.config import get_settings
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(get_settings(), "anonymous_session_db_path",
                      str(tmp_path_factory.mktemp("anonymous-session-storage") / "sessions.sqlite3"))
        yield
