"""Pydantic schemas for authentication API."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


BCRYPT_PASSWORD_MAX_BYTES = 72


class UserBase(BaseModel):
    """Base user schema."""

    email: EmailStr
    full_name: Optional[str] = None


class UserCreate(UserBase):
    """User registration schema."""

    password: str = Field(..., min_length=8, max_length=BCRYPT_PASSWORD_MAX_BYTES)

    @field_validator("password")
    @classmethod
    def _check_password_bytes(cls, password: str) -> str:
        if len(password.encode("utf-8")) > BCRYPT_PASSWORD_MAX_BYTES:
            raise ValueError("Password must be at most 72 bytes in UTF-8")
        return password


class UserResponse(UserBase):
    """User response schema."""

    id: str
    is_active: bool
    is_superuser: bool
    created_at: datetime
    updated_at: datetime
    last_login: Optional[datetime] = None
    default_llm_provider: str
    retrieval_k: int

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_doc(cls, user) -> "UserResponse":
        return cls(
            id=str(user.id),
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
            is_superuser=user.is_superuser,
            created_at=user.created_at,
            updated_at=user.updated_at,
            last_login=user.last_login,
            default_llm_provider=user.default_llm_provider,
            retrieval_k=user.retrieval_k,
        )


class Token(BaseModel):
    """Token response schema."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class LoginRequest(BaseModel):
    """Login request schema."""

    email: EmailStr
    password: str = Field(..., min_length=1)
    remember_me: bool = False


class RefreshRequest(BaseModel):
    """Token refresh request."""

    refresh_token: str


class MessageResponse(BaseModel):
    """Generic message response."""

    message: str
