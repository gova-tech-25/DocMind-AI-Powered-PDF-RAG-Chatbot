"""Compose the anonymous session and health routes for the app."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.health import router as health_router
from app.api.v1.session import router as session_router

api_router = APIRouter()

api_router.include_router(health_router, prefix="/health", tags=["health"])
api_router.include_router(session_router, prefix="/session", tags=["anonymous session"])

__all__ = ["api_router"]
