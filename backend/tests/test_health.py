"""Smoke tests for the FastAPI application."""

import httpx
import pytest

from app.main import app
from app.api.v1.health import health
from test_anonymous_session_api import api
from test_session_documents import pdf_api
from test_session_vector_index import index_api


async def test_root_health_endpoint():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "healthy"
        assert body["version"] == "1.0.0"


async def test_api_health_endpoint():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/api/v1/health/")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "healthy"


@pytest.mark.parametrize(
    "sqlite,chroma,embeddings,configured,provider_result,expected",
    [
        ("connected", "connected", True, False, "unconfigured", 200),
        ("connected", "connected", True, True, "not_checked", 200),
        ("connected", "connected", True, True, "unavailable", 200),
        ("unavailable", "connected", True, True, "metadata_available", 503),
        ("connected", "unavailable", True, True, "metadata_available", 503),
        ("connected", "connected", False, True, "metadata_available", 503),
    ],
)
async def test_readiness_separates_core_dependencies_and_provider(
    monkeypatch, sqlite, chroma, embeddings, configured, provider_result, expected
):
    async def probe_storage(request):
        return {"sqlite": sqlite}

    async def probe_chroma():
        return chroma

    async def probe_provider():
        return "gemini", configured, provider_result

    monkeypatch.setattr(health, "_required_storage", probe_storage)
    monkeypatch.setattr(health, "_chroma_status", probe_chroma)
    monkeypatch.setattr(health, "embeddings_ready", lambda: embeddings)
    monkeypatch.setattr(health, "provider_status", probe_provider)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        liveness = await client.get("/api/v1/health/")
        readiness = await client.get("/api/v1/health/ready")
    assert liveness.status_code == 200
    assert readiness.status_code == expected
    body = readiness.json()
    assert body["status"] == ("ready" if expected == 200 else "not_ready")
    assert set(body["checks"]) == set(body["details"]) == {"sqlite", "chromadb", "embeddings", "llm_provider"}
    assert body["checks"]["llm_provider"] is configured
    assert body["details"]["llm_provider"] == provider_result
    assert body["provider"] == {"name": "gemini", "configured": configured, "status": provider_result}


@pytest.mark.parametrize("dependency", ["sqlite", "pdf_storage", "vector_storage"])
def test_required_private_storage_becomes_unready(index_api, monkeypatch, dependency):
    instance, index = index_api

    async def chroma_connected():
        return "connected"

    monkeypatch.setattr(health, "_chroma_status", chroma_connected)
    monkeypatch.setattr(health, "embeddings_ready", lambda: True)
    path = {
        "sqlite": instance.repo.path,
        "pdf_storage": instance.app.state.session_pdfs.root,
        "vector_storage": index.root,
    }[dependency]
    route = "/api/v1/health/ready"
    assert instance.http.get(route).status_code == 200
    moved = path.with_name(path.name + ".offline")
    path.rename(moved)
    try:
        response = instance.http.get(route)
        assert response.status_code == 503
        assert response.json()["details"][dependency] == "unavailable"
        assert {"mongodb", "redis"}.isdisjoint(response.json()["details"])
        assert str(path) not in response.text
        assert instance.http.get("/api/v1/health/").status_code == 200
    finally:
        moved.rename(path)
    assert instance.http.get(route).status_code == 200
