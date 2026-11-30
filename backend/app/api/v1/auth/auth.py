"""Authentication API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pymongo.errors import PyMongoError

from app.config import get_settings
from app.core.security import get_current_user
from app.models import User
from app.schemas.auth import (
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    Token,
    UserCreate,
    UserResponse,
)
from app.services.auth_service import (
    DuplicateEmailError,
    authenticate_user,
    create_user,
    revoke_session,
    rotate_session,
    start_session,
    update_last_login,
)

router = APIRouter()


@router.post("/register", response_model=Token, status_code=status.HTTP_201_CREATED)
async def register(user_data: UserCreate) -> Token:
    """Register a new user."""
    try:
        user = await create_user(
            email=user_data.email,
            password=user_data.password,
            full_name=user_data.full_name,
        )
    except DuplicateEmailError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return await start_session(user)


@router.post("/login", response_model=Token)
async def login(login_data: LoginRequest) -> Token:
    """Login and return access + refresh tokens."""
    user = await authenticate_user(login_data.email, login_data.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    await update_last_login(user)

    return await start_session(user)


@router.post("/refresh", response_model=Token)
async def refresh_token(refresh_data: RefreshRequest) -> Token:
    """Refresh access token using refresh token."""
    try:
        return await rotate_session(refresh_data.refresh_token)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except PyMongoError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Session service is temporarily unavailable"
        ) from exc


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Get current user profile."""
    return UserResponse.from_doc(current_user).model_copy(
        update={"default_llm_provider": get_settings().llm_provider}
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(refresh_data: RefreshRequest) -> MessageResponse:
    """Revoke the session identified by the submitted refresh token."""
    try:
        await revoke_session(refresh_data.refresh_token)
    except PyMongoError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Session service is temporarily unavailable"
        ) from exc

    return MessageResponse(message="Successfully logged out")
