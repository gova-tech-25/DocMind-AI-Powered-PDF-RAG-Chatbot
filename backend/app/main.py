"""Main FastAPI application factory."""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.config import get_settings
from app.core.admission import RequestBodyLimitMiddleware, UploadAdmission
from app.core.resource_admission import ResourceAdmission, private_runtime_lease
from app.database import close_database, init_database
from app.research.writer import ResearchWriter
from app.services.llm_service import warm_prompt_templates
from app.services.provider_config import ProviderUnavailable
from app.services.rag_service import get_embeddings
from app.sessions.repository import SessionRepository
from app.sessions.service import AnonymousSessionService
from app.sessions.http import SessionBoundaryMiddleware, SessionHTTPAdmission
from app.sessions.authorization import SessionAuthorizer, authorize_session_upload
from app.sessions.operations import OperationCoordinator
from app.sessions.lifecycle import SessionLifecycle
from app.sessions.pdf_storage import SessionPDFStorage
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()


async def _warm_embeddings(app: FastAPI) -> None:
    try:
        await app.state.anonymous_session_repository._thread(get_embeddings)
    except Exception as exc:
        app.state.embedding_status = "unavailable"
        logger.warning("Embedding model warm-up failed ({})", type(exc).__name__)


async def _close_index(index):
    try:
        await index.close()
    except Exception:
        logger.warning("Anonymous vector client did not close cleanly")


async def _close_when_idle(stack, lifecycle, warmup):
    # Uvicorn can stop the application before a trusted native call returns.
    # Until it settles, keep the stores and exclusive leases together.
    while (lifecycle is not None and not lifecycle.idle) or (warmup is not None and not warmup.done()):
        await asyncio.sleep(0.05)
    await stack.aclose()
    logger.info("Shutting down PDF RAG Chatbot API")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Handle application startup and shutdown."""
    logger.info("Starting up PDF RAG Chatbot API")
    await asyncio.to_thread(warm_prompt_templates)

    if os.environ.get("WEB_CONCURRENCY", "1") != "1":
        raise RuntimeError("DocMind requires one application worker per private storage root.")
    resources = app.state.resource_admission
    repository = SessionRepository(Path(_settings.anonymous_session_db_path),
                                   busy_timeout_ms=_settings.anonymous_session_busy_timeout_ms, disk=resources.disk)
    app.state.anonymous_session_repository = repository
    app.state.anonymous_sessions = AnonymousSessionService(
        repository, inactivity_seconds=_settings.anonymous_session_inactivity_seconds,
    )
    warmup = None
    lifecycle = None
    index = None
    research = None
    app.state.research_metrics = None
    leases = ExitStack()
    app.state.private_storage_leases = leases
    storage = AsyncExitStack()
    storage.callback(leases.close)
    storage.push_async_callback(repository.close)
    try:
        await repository.initialize()
        if sys.platform == "linux":
            leases.enter_context(private_runtime_lease(repository.path.parent))
        from app.sessions.cleanup import PDFCleanup, VectorCleanup, check_resource_roots, reconcile_startup

        pdfs = SessionPDFStorage(_settings, repository, app.state.anonymous_sessions)
        await check_resource_roots(pdfs, pdf_enabled=_settings.anonymous_pdf_enabled,
                                   vector_enabled=_settings.anonymous_index_enabled)
        if _settings.anonymous_conversations_enabled:
            from app.sessions.resources import ConversationRepository, MessageRepository, SelectionRepository
            session_clock = lambda: app.state.anonymous_sessions.clock()
            app.state.session_conversations = ConversationRepository(repository, session_clock)
            app.state.session_messages = MessageRepository(repository, session_clock)
            app.state.session_selections = SelectionRepository(repository, session_clock)
            app.state.conversations_per_session = _settings.anonymous_conversations_per_session
        if _settings.anonymous_pdf_enabled:
            await pdfs.initialize(recover=False)
            leases.enter_context(private_runtime_lease(pdfs.root))
            app.state.session_pdfs = pdfs
        elif sys.platform == "linux" and pdfs.root.is_dir():
            leases.enter_context(private_runtime_lease(pdfs.root))
        if _settings.anonymous_index_enabled:
            from app.sessions.vector_index import SessionVectorIndex
            index = SessionVectorIndex(pdfs, _settings, admission=resources)
            storage.push_async_callback(_close_index, index)
            try:
                await pdfs._io(index.initialize)
            except Exception:
                raise RuntimeError("Anonymous vector storage unavailable") from None
            app.state.session_index = index
        # This app owns the shared client only once it starts initialization.
        # A second lifespan rejected by the lease must not close another app's client.
        storage.push_async_callback(close_database)
        try:
            await init_database()
            logger.info("Database initialization completed")
        except Exception as e:
            logger.error("Failed to initialize database ({})", type(e).__name__)
            raise RuntimeError("Database initialization failed") from None
        service = app.state.anonymous_sessions
        vectors = VectorCleanup(pdfs, index)
        recovery = await reconcile_startup(pdfs, vectors)
        temporary_metrics = getattr(app.state, "temporary_query_metrics", None)
        operations = OperationCoordinator(SessionAuthorizer(service,_settings),
            max_operations=_settings.anonymous_session_operation_limit,
            poll_seconds=_settings.anonymous_session_operation_poll_seconds,
            on_terminal=temporary_metrics.clear_owner if temporary_metrics is not None else None)
        service.on_terminal = operations.terminate
        handlers = (PDFCleanup(pdfs), vectors)
        lifecycle = SessionLifecycle(service,operations,
            sweep_seconds=_settings.anonymous_session_sweep_seconds,
            batch_size=_settings.anonymous_session_cleanup_batch,
            drain_seconds=_settings.anonymous_session_drain_seconds,
            handler_seconds=_settings.anonymous_session_handler_seconds,
            retry_seconds=_settings.anonymous_session_retry_seconds,
            retry_max_seconds=_settings.anonymous_session_retry_max_seconds,
            retention_seconds=_settings.anonymous_session_completed_retention_seconds,
            handlers=handlers, required_stores=frozenset(handler.store for handler in handlers),
            remove_resources=True, document_recovery=recovery)
        app.state.session_operations = operations
        app.state.session_lifecycle = lifecycle
        await lifecycle.start()
        app.state.embedding_status = "warming_up"
        warmup = asyncio.create_task(_warm_embeddings(app))
        if _settings.research_metrics_root is not None:
            research = ResearchWriter(Path(_settings.research_metrics_root), protected=(
                repository.path.parent, pdfs.root, Path(_settings.upload_dir), Path(_settings.chroma_persist_dir),
            ))
            try:
                research.start()
            except RuntimeError:
                logger.warning("Research persistence could not start; RAG continues")
            else:
                app.state.research_metrics = research
        yield
    finally:
        if research is not None:
            research.stop()
        try:
            try:
                if lifecycle is not None:
                    await lifecycle.stop()
            finally:
                if warmup is not None:
                    warmup.cancel()
                    await asyncio.wait({warmup}, timeout=_settings.anonymous_session_drain_seconds)
                if (lifecycle is None or lifecycle.idle) and (warmup is None or warmup.done()):
                    await _close_when_idle(storage, lifecycle, warmup)
                else:
                    logger.warning("Anonymous shutdown retained storage while work drains")
                    app.state.pending_storage_close = asyncio.create_task(_close_when_idle(storage, lifecycle, warmup))
        finally:
            if research is not None:
                await research.wait()


def create_application(*, anonymous_local_provider_factory=None) -> FastAPI:
    """Create and configure the FastAPI application."""
    _settings.validate_anonymous_features()
    if anonymous_local_provider_factory is not None and not callable(anonymous_local_provider_factory):
        raise ValueError("Anonymous generation requires a trusted local provider factory")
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

    app.state.resource_admission = ResourceAdmission(_settings)
    app.state.upload_admission = UploadAdmission(_settings, authorize_session_upload)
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
    if _settings.research_analytics_enabled:
        from app.research.analytics_adapter import analytics_router

        app.include_router(analytics_router(_settings), prefix=_settings.api_v1_prefix)
    if _settings.anonymous_conversations_enabled:
        from app.api.v1.session_conversations import router as session_conversations
        app.include_router(session_conversations, prefix=_settings.api_v1_prefix)
    if _settings.anonymous_query_enabled:
        from app.api.v1.session_query import router as session_query
        from app.research.session_metrics import TemporaryQueryMetrics
        from app.sessions.query import SessionQueries

        app.state.session_queries = SessionQueries(
            admission=app.state.resource_admission,
            generation_timeout=_settings.anonymous_generation_timeout_seconds,
            context_profiles=_settings.anonymous_generation_context_profiles,
        )
        app.state.session_generation_enabled = _settings.anonymous_generation_enabled
        app.state.session_query_provider_factory = anonymous_local_provider_factory
        app.state.temporary_query_metrics = TemporaryQueryMetrics(
            max_age=min(3600, _settings.anonymous_session_inactivity_seconds))
        app.include_router(session_query, prefix=_settings.api_v1_prefix)
    if _settings.anonymous_pdf_enabled:
        from app.api.v1.session_documents import router as session_documents
        app.include_router(session_documents, prefix=_settings.api_v1_prefix)
        if _settings.anonymous_index_enabled:
            from app.api.v1.session_documents import index_router
            app.include_router(index_router, prefix=_settings.api_v1_prefix)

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
