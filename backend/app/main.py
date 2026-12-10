"""Main FastAPI application factory."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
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

    try:
        await init_database()
        logger.info("Database initialization completed")
    except Exception as e:
        logger.error("Failed to initialize database ({})", type(e).__name__)
        raise RuntimeError("Database initialization failed") from None

    app.state.embedding_status = "warming_up"
    warmup = asyncio.create_task(_warm_embeddings(app))
    try:
        yield
    finally:
        warmup.cancel()
        with suppress(asyncio.CancelledError):
            await warmup
        logger.info("Shutting down PDF RAG Chatbot API")
        await close_database()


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
