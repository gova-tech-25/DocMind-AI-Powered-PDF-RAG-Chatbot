"""Main FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.v1 import api_router
from app.config import get_settings
from app.database import close_database, init_database
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Handle application startup and shutdown."""
    logger.info("Starting up PDF RAG Chatbot API")

    try:
        await init_database()
        logger.info("Database initialization completed")
    except Exception as e:
        logger.error("Failed to initialize database: {}", e)
        raise HTTPException(
            status_code=500,
            detail=f"Database initialization failed: {str(e)}",
        )

    yield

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

    # CORS middleware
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

    # Serve uploaded files
    app.mount("/uploads", StaticFiles(directory=_settings.upload_path), name="uploads")

    # Serve logs (in production, use reverse proxy)
    app.mount("/logs", StaticFiles(directory="logs"), name="logs")

    # Health check endpoint (duplicate of /api/v1/health/ for root access)
    @app.get("/health", response_model=dict)
    async def root_health() -> dict:
        return {"status": "healthy", "version": "1.0.0"}

    # Global exception handler
    @app.exception_handler(Exception)
    async def global_exception_handler(request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled exception: {}", exc, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "message": "Internal server error",
                    "detail": str(exc) if _settings.debug else "Internal server error",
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

    # CORS middleware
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

    # Serve uploaded files
    app.mount("/uploads", StaticFiles(directory=_settings.upload_path), name="uploads")

    # Serve logs (in production, use reverse proxy)
    app.mount("/logs", StaticFiles(directory="logs"), name="logs")

    # Health check endpoint (duplicate of /api/v1/health/ for root access)
    @app.get("/health", response_model=dict)
    async def root_health() -> dict:
        return {"status": "healthy", "version": "1.0.0"}

    # Global exception handler
    @app.exception_handler(Exception)
    async def global_exception_handler(request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled exception: {}", exc, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "message": "Internal server error",
                    "detail": str(exc) if _settings.debug else "Internal server error",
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