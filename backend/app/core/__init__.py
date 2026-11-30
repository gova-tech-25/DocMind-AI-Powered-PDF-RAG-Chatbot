"""Core package."""

from __future__ import annotations

from app.core.exceptions import AppException, ForbiddenException, NotFoundException

__all__ = [
    "AppException",
    "NotFoundException",
    "ForbiddenException",
    "get_current_user",
]


def __getattr__(name: str):
    if name == "get_current_user":
        from app.core.security import get_current_user

        return get_current_user
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
