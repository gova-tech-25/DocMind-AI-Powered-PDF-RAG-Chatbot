"""Separate liveness and dependency readiness."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request, Response, status
from redis.asyncio import Redis

from app.config import get_settings
from app.database import get_chroma_client, get_mongo_client
from app.schemas.health import HealthResponse, ProviderAvailability, ReadinessResponse
from app.services.provider_config import provider_status
from app.services.rag_service import embeddings_ready

router = APIRouter()


@router.get("/", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """Liveness never depends on a network probe."""
    settings = get_settings()
    return HealthResponse(
        status="healthy",
        version="1.0.0",
        environment="development" if settings.debug else "production",
    )


async def _mongo_status() -> str:
    try:
        await asyncio.wait_for(get_mongo_client().admin.command("ping"), timeout=2)
    except Exception:
        return "unavailable"
    return "connected"


async def _chroma_status() -> str:
    try:
        await asyncio.wait_for(asyncio.to_thread(lambda: get_chroma_client().heartbeat()), timeout=2)
    except Exception:
        return "unavailable"
    return "connected"


async def _redis_status() -> str:
    url = get_settings().redis_url
    if not url:
        return "not_configured"
    try:
        async with Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1) as client:
            return "connected" if await asyncio.wait_for(client.ping(), timeout=1.5) else "unavailable"
    except Exception:
        return "unavailable"


@router.get("/ready", response_model=ReadinessResponse, responses={503: {"model": ReadinessResponse}})
async def readiness_check(request: Request, response: Response) -> ReadinessResponse:
    """Check core dependencies and report optional services separately."""
    mongodb, chromadb, redis, (provider, configured, availability) = await asyncio.gather(
        _mongo_status(), _chroma_status(), _redis_status(), provider_status()
    )
    embedded = embeddings_ready()
    required = {"mongodb": mongodb == "connected", "chromadb": chromadb == "connected", "embeddings": embedded}
    ready = all(required.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        checks={**required, "redis": redis == "connected", "llm_provider": configured},
        details={
            "mongodb": mongodb,
            "chromadb": chromadb,
            "embeddings": "loaded" if embedded else getattr(request.app.state, "embedding_status", "not_loaded"),
            "redis": redis,
            "llm_provider": availability,
        },
        provider=ProviderAvailability(name=provider, configured=configured, status=availability),
    )
