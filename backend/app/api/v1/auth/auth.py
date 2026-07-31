"""Authentication API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status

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
    TokenBlacklist,
    authenticate_user,
    create_access_token,
    create_refresh_token,
    decode_token,
    update_last_login,
)

router = APIRouter()


@router.post("/register", response_model=Token, status_code=status.HTTP_201_CREATED)
async def register(user_data: UserCreate) -> Token:
    """Register a new user."""
    from app.services.auth_service import create_user

    user = await create_user(
        email=user_data.email,
        password=user_data.password,
        full_name=user_data.full_name,
    )

    access_token = create_access_token(subject=str(user.id))
    refresh_token = create_refresh_token(subject=str(user.id))

    return Token(access_token=access_token, refresh_token=refresh_token)


@router.post("/login", response_model=Token)
async def login(login_data: LoginRequest, response: Response) -> Token:
    """Login and return access + refresh tokens."""
    user = await authenticate_user(login_data.email, login_data.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    await update_last_login(user)

    access_token = create_access_token(subject=str(user.id))
    refresh_token = create_refresh_token(subject=str(user.id))

    return Token(access_token=access_token, refresh_token=refresh_token)


@router.post("/refresh", response_model=Token)
async def refresh_token(refresh_data: RefreshRequest) -> Token:
    """Refresh access token using refresh token."""
    try:
        payload = decode_token(refresh_data.refresh_token)
        if payload.get("type") != "refresh":
            raise ValueError("Invalid token type")

        user_id = payload.get("sub")
        if not user_id:
            raise ValueError("Invalid token payload")

        # Check if refresh token is blacklisted
        if TokenBlacklist.is_blacklisted(refresh_data.refresh_token):
            raise ValueError("Token has been revoked")

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Create new tokens
    access_token = create_access_token(subject=user_id)
    new_refresh_token = create_refresh_token(subject=user_id)

    # Blacklist old refresh token
    TokenBlacklist.add(refresh_data.refresh_token)

    return Token(access_token=access_token, refresh_token=new_refresh_token)


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Get current user profile."""
    return UserResponse(
        id=str(current_user.id),
        email=current_user.email,
        full_name=current_user.full_name,
        is_active=current_user.is_active,
        is_superuser=current_user.is_superuser,
        created_at=current_user.created_at,
        last_login=current_user.last_login,
        default_llm_provider=current_user.default_llm_provider,
        retrieval_k=current_user.retrieval_k,
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(refresh_data: RefreshRequest) -> MessageResponse:
    """Logout by blacklisting refresh token."""
    try:
        payload = decode_token(refresh_data.refresh_token)
        if payload.get("type") != "refresh":
            raise ValueError("Invalid token type")

        TokenBlacklist.add(refresh_data.refresh_token)

    except ValueError:
        pass  # Token already invalid, just succeed

    return MessageResponse(message="Successfully logged out")