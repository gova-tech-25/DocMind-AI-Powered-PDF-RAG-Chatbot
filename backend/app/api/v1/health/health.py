"""Health check API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.config import get_settings
from app.database import get_chroma_client, get_mongo_client
from app.schemas.health import HealthResponse, ReadinessResponse

router = APIRouter()


@router.get("/", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """Basic health check."""
    settings = get_settings()
    return HealthResponse(
        status="healthy",
        version="1.0.0",
        environment="development" if settings.debug else "production",
    )


@router.get("/ready", response_model=ReadinessResponse)
async def readiness_check() -> ReadinessResponse:
    """Readiness check with dependency verification."""
    checks = {}
    details = {}

    # Check MongoDB
    try:
        client = get_mongo_client()
        await client.admin.command("ping")
        checks["mongodb"] = True
        details["mongodb"] = "connected"
    except Exception as e:
        checks["mongodb"] = False
        details["mongodb"] = f"error: {e}"

    # Check ChromaDB
    try:
        client = get_chroma_client()
        client.heartbeat()
        checks["chromadb"] = True
        details["chromadb"] = "connected"
    except Exception as e:
        checks["chromadb"] = False
        details["chromadb"] = f"error: {e}"

    # Check LLM provider (basic config check)
    settings = get_settings()
    provider_configured = False
    if settings.llm_provider == "gemini" and settings.gemini_api_key:
        provider_configured = True
    elif settings.llm_provider == "groq" and settings.groq_api_key:
        provider_configured = True
    elif settings.llm_provider == "ollama":
        provider_configured = True
    elif settings.llm_provider == "huggingface" and settings.huggingface_api_token:
        provider_configured = True

    checks["llm_provider"] = provider_configured
    details["llm_provider"] = settings.llm_provider if provider_configured else "not configured"

    all_ready = all(checks.values())

    return ReadinessResponse(
        status="ready" if all_ready else "not_ready",
        checks=checks,
        details=details,
    )