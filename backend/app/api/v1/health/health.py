"""Separate liveness and dependency readiness."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request, Response, status

from app.config import get_settings
from app.database import get_chroma_client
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


async def _storage_status(service) -> str:
    if service is None:
        return "unavailable"
    try:
        await asyncio.wait_for(service.check_readiness(), timeout=2)
    except Exception:
        return "unavailable"
    return "connected"


async def _required_storage(request: Request) -> dict[str, str]:
    settings = get_settings()
    state = request.app.state
    services = {"sqlite": getattr(state, "anonymous_session_repository", None)}
    if settings.anonymous_pdf_enabled:
        services["pdf_storage"] = getattr(state, "session_pdfs", None)
    if settings.anonymous_index_enabled:
        services["vector_storage"] = getattr(state, "session_index", None)
    results = await asyncio.gather(*(_storage_status(service) for service in services.values()))
    return dict(zip(services, results, strict=True))


async def _chroma_status() -> str:
    try:
        await asyncio.wait_for(asyncio.to_thread(lambda: get_chroma_client().heartbeat()), timeout=2)
    except Exception:
        return "unavailable"
    return "connected"


@router.get("/ready", response_model=ReadinessResponse, responses={503: {"model": ReadinessResponse}})
async def readiness_check(request: Request, response: Response) -> ReadinessResponse:
    """Check core dependencies and report optional services separately."""
    storage, chromadb, (provider, configured, availability) = await asyncio.gather(
        _required_storage(request), _chroma_status(), provider_status()
    )
    storage["chromadb"] = chromadb
    embedded = embeddings_ready()
    required = {name: result == "connected" for name, result in storage.items()}
    required["embeddings"] = embedded
    ready = all(required.values())
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        checks={**required, "llm_provider": configured},
        details={
            **storage,
            "embeddings": "loaded" if embedded else getattr(request.app.state, "embedding_status", "not_loaded"),
            "llm_provider": availability,
        },
        provider=ProviderAvailability(name=provider, configured=configured, status=availability),
    )
