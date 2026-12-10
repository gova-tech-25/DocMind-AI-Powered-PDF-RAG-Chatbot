"""Main FastAPI application factory."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1 import api_router
from app.config import get_settings
from app.core.admission import RequestBodyLimitMiddleware, UploadAdmission
from app.database import close_database, init_database
from app.services.llm_service import warm_prompt_templates
from app.services.provider_config import ProviderUnavailable
from app.services.rag_service import get_embeddings
from app.sessions.repository import SessionRepository
from app.sessions.service import AnonymousSessionService
from app.sessions.http import SessionBoundaryMiddleware, SessionHTTPAdmission
from app.sessions.authorization import SessionAuthorizer
from app.sessions.operations import OperationCoordinator
from app.sessions.lifecycle import SessionLifecycle
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()


async def _warm_embeddings(app: FastAPI) -> None:
    try:
        await asyncio.to_thread(get_embeddings)
    except Exception as exc:
        app.state.embedding_status = "unavailable"
        logger.warning("Embedding model warm-up failed ({})", type(exc).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Handle application startup and shutdown."""
    logger.info("Starting up PDF RAG Chatbot API")
    await asyncio.to_thread(warm_prompt_templates)

    repository = SessionRepository(Path(_settings.anonymous_session_db_path),
                                   busy_timeout_ms=_settings.anonymous_session_busy_timeout_ms)
    app.state.anonymous_session_repository = repository
    app.state.anonymous_sessions = AnonymousSessionService(
        repository, inactivity_seconds=_settings.anonymous_session_inactivity_seconds,
    )
    warmup = None
    lifecycle = None
    try:
        await repository.initialize()
        try:
            await init_database()
            logger.info("Database initialization completed")
        except Exception as e:
            logger.error("Failed to initialize database ({})", type(e).__name__)
            raise RuntimeError("Database initialization failed") from None
        service = app.state.anonymous_sessions
        operations = OperationCoordinator(SessionAuthorizer(service,_settings),
            max_operations=_settings.anonymous_session_operation_limit,
            poll_seconds=_settings.anonymous_session_operation_poll_seconds)
        service.on_terminal = operations.terminate
        lifecycle = SessionLifecycle(service,operations,
            sweep_seconds=_settings.anonymous_session_sweep_seconds,
            batch_size=_settings.anonymous_session_cleanup_batch,
            drain_seconds=_settings.anonymous_session_drain_seconds,
            handler_seconds=_settings.anonymous_session_handler_seconds,
            retry_seconds=_settings.anonymous_session_retry_seconds,
            retry_max_seconds=_settings.anonymous_session_retry_max_seconds,
            retention_seconds=_settings.anonymous_session_completed_retention_seconds)
        app.state.session_operations = operations
        app.state.session_lifecycle = lifecycle
        await lifecycle.start()
        app.state.embedding_status = "warming_up"
        warmup = asyncio.create_task(_warm_embeddings(app))
        yield
    finally:
        if lifecycle is not None:
            await lifecycle.stop()
        if warmup is not None:
            warmup.cancel()
            with suppress(asyncio.CancelledError):
                await warmup
        logger.info("Shutting down PDF RAG Chatbot API")
        try:
            await close_database()
        finally:
            await repository.close()


def create_application() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="PDF RAG Chatbot API",
        description=(
            "A Retrieval-Augmented Generation (RAG) chatbot API that lets you "
            "upload PDF documents and have contextual, memory-aware conversations "
            "with their contents — built entirely with free-tier or self-hosted AI models."
        ),
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    app.state.upload_admission = UploadAdmission(_settings)
    app.state.session_http_admission = SessionHTTPAdmission(_settings)
    app.add_middleware(RequestBodyLimitMiddleware, settings=_settings)

    # CORS remains outside admission errors as well as successful responses.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Requested-With",
            "Accept",
            "Origin",
            "User-Agent",
        ],
    )

    # Session cookies have a separate exact CORS/transport/no-store policy.
    app.add_middleware(SessionBoundaryMiddleware, settings=_settings)

    # Include API routers
    app.include_router(api_router, prefix=_settings.api_v1_prefix)

    # Health check endpoint (duplicate of /api/v1/health/ for root access)
    @app.get("/health", response_model=dict)
    async def root_health() -> dict:
        return {"status": "healthy", "version": "1.0.0"}

    @app.exception_handler(ProviderUnavailable)
    async def provider_exception_handler(request: Request, exc: ProviderUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    # Global exception handler
    @app.exception_handler(Exception)
    async def global_exception_handler(request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled exception ({})", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "message": "Internal server error",
                    "detail": "Internal server error",
                },
                "path": request.url.path,
            },
        )

    return app


# Create the application instance
app = create_application()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=_settings.debug,
        log_level=_settings.log_level.lower(),
        access_log=True,
    )
