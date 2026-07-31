"""Pydantic schemas for authentication API."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, EmailStr, Field


class UserBase(BaseModel):
    """Base user schema."""

    email: EmailStr
    full_name: Optional[str] = None


class UserCreate(UserBase):
    """User registration schema."""

    password: str = Field(..., min_length=8, max_length=128)


class UserUpdate(BaseModel):
    """User update schema."""

    full_name: Optional[str] = None
    default_llm_provider: Optional[str] = None
    retrieval_k: Optional[int] = Field(None, ge=1, le=20)


class UserResponse(UserBase):
    """User response schema."""

    id: str
    is_active: bool
    is_superuser: bool
    created_at: datetime
    last_login: Optional[datetime] = None
    default_llm_provider: str
    retrieval_k: int

    class Config:
        from_attributes = True


class Token(BaseModel):
    """Token response schema."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class TokenPayload(BaseModel):
    """JWT token payload."""

    sub: str
    exp: int
    type: str = "access"


class LoginRequest(BaseModel):
    """Login request schema."""

    email: EmailStr
    password: str
    remember_me: bool = False


class RefreshRequest(BaseModel):
    """Token refresh request."""

    refresh_token: str


class MessageResponse(BaseModel):
    """Generic message response."""

    message: str