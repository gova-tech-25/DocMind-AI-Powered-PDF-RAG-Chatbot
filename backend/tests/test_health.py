"""Smoke tests for the FastAPI application."""

import httpx
import pytest

from app.main import app
from app.api.v1.health import health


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
    "mongo,chroma,embeddings,redis,configured,provider_result,expected",
    [
        ("connected", "connected", True, "unavailable", False, "unconfigured", 200),
        ("connected", "connected", True, "not_configured", True, "not_checked", 200),
        ("connected", "connected", True, "connected", True, "unavailable", 200),
        ("unavailable", "connected", True, "connected", True, "metadata_available", 503),
        ("connected", "unavailable", True, "connected", True, "metadata_available", 503),
        ("connected", "connected", False, "connected", True, "metadata_available", 503),
    ],
)
async def test_readiness_separates_core_and_optional_dependencies(
    monkeypatch, mongo, chroma, embeddings, redis, configured, provider_result, expected
):
    async def probe_mongo():
        return mongo

    async def probe_chroma():
        return chroma

    async def probe_redis():
        return redis

    async def probe_provider():
        return "gemini", configured, provider_result

    monkeypatch.setattr(health, "_mongo_status", probe_mongo)
    monkeypatch.setattr(health, "_chroma_status", probe_chroma)
    monkeypatch.setattr(health, "_redis_status", probe_redis)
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
    assert body["details"]["redis"] == redis
    assert body["provider"] == {"name": "gemini", "configured": configured, "status": provider_result}
