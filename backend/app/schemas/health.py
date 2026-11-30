"""Pydantic schemas for health API."""

from __future__ import annotations

from typing import Dict, Optional

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Health check response."""

    status: str
    version: str = "1.0.0"
    environment: str


class ProviderAvailability(BaseModel):
    name: str
    configured: bool
    status: str


class ReadinessResponse(BaseModel):
    """Readiness check response."""

    status: str
    checks: Dict[str, bool]
    details: Optional[Dict[str, str]] = None
    provider: ProviderAvailability
