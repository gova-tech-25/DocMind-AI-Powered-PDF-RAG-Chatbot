"""Prove startup and surviving imports are independent of retired services."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.core.retrieval_types import RetrievalDocument


BACKEND = Path(__file__).resolve().parents[1]
PROBE = """
import importlib.abc
from pathlib import Path
import sys

attempts = []


class RejectHistoricalImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {"beanie", "pymongo", "bson", "lazy_model", "redis"}:
            attempts.append("import:" + fullname)
            raise AssertionError("Unexpected historical import: " + fullname)


def audit(event, args):
    if event == "socket.getaddrinfo" and args[0] in {"retired-mongo.invalid", "retired-redis.invalid"}:
        attempts.append("DNS:" + args[0])
        raise AssertionError("Attempt to resolve obsolete service configuration")
    if event == "socket.connect" and isinstance(args[1], tuple):
        if args[1][1] in {27017, 27018, 6379, 6380}:
            attempts.append("socket:" + str(args[1][1]))
            raise AssertionError("Attempt to use an obsolete service socket")


sys.meta_path.insert(0, RejectHistoricalImports())
sys.addaudithook(audit)

from fastapi.testclient import TestClient
from langchain_core.embeddings import DeterministicFakeEmbedding

from app import main
from app.services import llm_service, provider_config, rag_service

assert not {"mongodb_uri", "mongodb_db", "redis_url"} & main._settings.__class__.model_fields.keys()
rag_service._embeddings_instance = DeterministicFakeEmbedding(size=16)
legacy_root = Path("retired-volume")
legacy_root.mkdir()
legacy = {legacy_root / name: name.encode() for name in ["metadata", "uploads", "vectors"]}
for path, data in legacy.items():
    path.write_bytes(data)
for _ in range(2):
    with TestClient(main.create_application(), base_url="https://testserver") as client:
        assert client.get("/health").status_code == 200
        ready = client.get("/api/v1/health/ready")
        assert ready.status_code == 200, ready.text
        assert {"mongodb", "redis"}.isdisjoint(ready.json()["checks"])
        assert {"mongodb", "redis"}.isdisjoint(ready.json()["details"])
        assert client.post("/api/v1/session", headers={"Origin": "https://testserver"}).status_code == 201
assert {p: p.read_bytes() for p in legacy_root.iterdir()} == legacy
assert not attempts, attempts
"""


def verify_startup(tmp_path, obsolete_settings):
    env = dict(os.environ, PYTHONPATH=str(BACKEND), LLM_METADATA_PROBES="false",
               ANONYMOUS_SESSION_DB_PATH=str(tmp_path / "private/sessions.sqlite3"),
               ANONYMOUS_SESSION_ALLOWED_ORIGINS='["https://testserver"]',
               ANONYMOUS_PDF_ENABLED="false", ANONYMOUS_INDEX_ENABLED="false",
               ANONYMOUS_CONVERSATIONS_ENABLED="false", ANONYMOUS_QUERY_ENABLED="false",
               ANONYMOUS_GENERATION_ENABLED="false", CHROMA_PERSIST_DIR=str(tmp_path / "vectors"))
    env.pop("MONGODB_URI", None)
    env.pop("MONGODB_DB", None)
    env.pop("REDIS_URL", None)
    env.update(obsolete_settings)
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("obsolete_uri", [None, "mongodb://127.0.0.1:27018", "mongodb://retired-mongo.invalid:27017"])
def test_fresh_startup_ignores_obsolete_configuration(tmp_path, obsolete_uri):
    configuration = {"MONGODB_URI": obsolete_uri, "MONGODB_DB": "retired_synthetic"} if obsolete_uri else {}
    verify_startup(tmp_path, configuration)


@pytest.mark.parametrize("obsolete_url", [None, "redis://127.0.0.1:6380/0", "redis://retired-redis.invalid:6379/0"])
def test_fresh_startup_ignores_obsolete_redis_configuration(tmp_path, obsolete_url):
    verify_startup(tmp_path, {"REDIS_URL": obsolete_url} if obsolete_url else {})


def test_neutral_retrieval_metadata_preserves_identifier_contract():
    record = RetrievalDocument(_id="ABCDEF" * 4, filename="stored.pdf", original_filename="report.pdf")
    assert record.model_dump(by_alias=True, mode="json") == {
        "_id": "abcdef" * 4, "filename": "stored.pdf", "original_filename": "report.pdf",
    }
