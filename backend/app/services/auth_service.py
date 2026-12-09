"""Authentication service with JWT and bcrypt."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Optional
from uuid import uuid4

import bcrypt
from beanie import PydanticObjectId
from jose import jwt
from pymongo.errors import DuplicateKeyError

from app.config import get_settings
from app.models import User
from app.schemas.auth import BCRYPT_PASSWORD_MAX_BYTES, Token
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()

class DuplicateEmailError(ValueError):
    """An account already exists for this email address."""


def hash_password(password: str) -> str:
    """Hash a password using bcrypt."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash."""
    try:
        # Existing accounts may have been hashed with bcrypt's old truncation behavior.
        return bcrypt.checkpw(
            plain_password.encode()[:BCRYPT_PASSWORD_MAX_BYTES], hashed_password.encode()
        )
    except ValueError:
        return False


def create_access_token(
    subject: str,
    expires_delta: Optional[timedelta] = None,
    *,
    session_id: str | None = None,
) -> str:
    """Create a JWT access token."""
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(
            minutes=_settings.access_token_expire_minutes
        )

    to_encode = {"sub": subject, "exp": expire, "type": "access", "jti": uuid4().hex}
    if session_id is not None:
        to_encode["sid"] = session_id
    encoded_jwt = jwt.encode(to_encode, _settings.secret_key, algorithm=_settings.algorithm)
    return encoded_jwt


def _issue_refresh_token(subject: str, session_id: str) -> tuple[str, str, datetime]:
    token_id = uuid4().hex
    expires_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(
        days=_settings.refresh_token_expire_days
    )
    claims = {
        "sub": subject,
        "exp": expires_at,
        "type": "refresh",
        "sid": session_id,
        "jti": token_id,
    }
    token = jwt.encode(claims, _settings.secret_key, algorithm=_settings.algorithm)
    return token, token_id, expires_at


def create_refresh_token(subject: str) -> str:
    """Create a JWT refresh token."""
    return _issue_refresh_token(subject, uuid4().hex)[0]


def decode_token(token: str) -> dict:
    """Decode and validate a JWT token."""
    try:
        payload = jwt.decode(
            token, _settings.secret_key, algorithms=[_settings.algorithm],
            options={"require_exp": True, "require_sub": True},
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise ValueError("Token has expired")
    except jwt.JWTError:
        raise ValueError("Invalid token") from None


async def get_user_by_email(email: str) -> Optional[User]:
    """Get user by email."""
    user = await User.find_one(User.email == email)
    if user is not None:
        return user
    return await User.find_one({"email": {"$regex": rf"\A{re.escape(email)}\z", "$options": "i"}})


async def get_user_by_id(user_id: str) -> Optional[User]:
    """Get user by ID."""
    if not PydanticObjectId.is_valid(user_id):
        return None
    return await User.get(user_id)


async def create_user(email: str, password: str, full_name: Optional[str] = None) -> User:
    """Create a new user."""
    existing = await get_user_by_email(email)
    if existing:
        raise DuplicateEmailError("Email already registered")

    hashed_password = hash_password(password)
    user = User(
        email=email.lower(),
        hashed_password=hashed_password,
        full_name=full_name,
    )
    try:
        await user.insert()
    except DuplicateKeyError:
        raise DuplicateEmailError("Email already registered") from None
    logger.info("Created new user: {}", email)
    return user


async def authenticate_user(email: str, password: str) -> Optional[User]:
    """Authenticate a user with email and password."""
    user = await get_user_by_email(email)
    if not user or not user.is_active:
        return None
    if not verify_password(password, user.hashed_password):
        return None
    return user


async def update_last_login(user: User) -> None:
    """Update user's last login timestamp."""
    user.last_login = datetime.now(timezone.utc)
    await user.save()


def _sessions():
    # Keep a standalone auth-service import independent of Chroma startup.
    from app.database import get_refresh_sessions

    return get_refresh_sessions()


def _refresh_claims(token: str) -> tuple[str, str, str]:
    claims = decode_token(token)
    if claims.get("type") != "refresh":
        raise ValueError("Invalid token type")
    subject, session_id, token_id = (claims.get(key) for key in ("sub", "sid", "jti"))
    if not all(isinstance(value, str) and value for value in (subject, session_id, token_id)):
        raise ValueError("Invalid refresh session")
    return subject, session_id, token_id


async def start_session(user: User) -> Token:
    subject = str(user.id)
    session_id = uuid4().hex
    refresh, token_id, expires_at = _issue_refresh_token(subject, session_id)
    await _sessions().insert_one({
        "_id": session_id,
        "user_id": subject,
        "token_id": token_id,
        "expires_at": expires_at,
    })
    return Token(access_token=create_access_token(subject, session_id=session_id), refresh_token=refresh)


async def rotate_session(token: str) -> Token:
    subject, session_id, token_id = _refresh_claims(token)
    user = await get_user_by_id(subject)
    if user is None or not user.is_active:
        raise ValueError("Invalid refresh session")

    replacement, new_token_id, expires_at = _issue_refresh_token(subject, session_id)
    result = await _sessions().update_one(
        {
            "_id": session_id,
            "user_id": subject,
            "token_id": token_id,
            "expires_at": {"$gt": datetime.now(timezone.utc)},
        },
        {"$set": {"token_id": new_token_id, "expires_at": expires_at}},
    )
    if result.modified_count != 1:
        raise ValueError("Refresh token has been revoked or already used")
    return Token(access_token=create_access_token(subject, session_id=session_id), refresh_token=replacement)


async def revoke_session(token: str) -> None:
    try:
        subject, session_id, _ = _refresh_claims(token)
    except ValueError:
        return
    # Revoke the session even if a concurrent refresh already advanced its token.
    await _sessions().delete_one({"_id": session_id, "user_id": subject})
