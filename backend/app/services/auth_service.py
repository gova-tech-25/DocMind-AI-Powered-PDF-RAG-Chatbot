"""Authentication service with JWT and bcrypt."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from jose import jwt
from passlib.context import CryptContext

from app.config import get_settings
from app.models import User
from app.utils.logging import get_logger

logger = get_logger(__name__)

_settings = get_settings()

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    """Hash a password using bcrypt."""
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash."""
    return pwd_context.verify(plain_password, hashed_password)


def create_access_token(
    subject: str,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """Create a JWT access token."""
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(
            minutes=_settings.access_token_expire_minutes
        )

    to_encode = {"sub": subject, "exp": expire, "type": "access"}
    encoded_jwt = jwt.encode(to_encode, _settings.secret_key, algorithm=_settings.algorithm)
    return encoded_jwt


def create_refresh_token(subject: str) -> str:
    """Create a JWT refresh token."""
    expire = datetime.now(timezone.utc) + timedelta(days=_settings.refresh_token_expire_days)
    to_encode = {"sub": subject, "exp": expire, "type": "refresh"}
    encoded_jwt = jwt.encode(to_encode, _settings.secret_key, algorithm=_settings.algorithm)
    return encoded_jwt


def decode_token(token: str) -> dict:
    """Decode and validate a JWT token."""
    try:
        payload = jwt.decode(token, _settings.secret_key, algorithms=[_settings.algorithm])
        return payload
    except jwt.ExpiredSignatureError:
        raise ValueError("Token has expired")
    except jwt.JWTError as e:
        raise ValueError(f"Invalid token: {e}")


async def get_user_by_email(email: str) -> Optional[User]:
    """Get user by email."""
    return await User.find_one(User.email == email)


async def get_user_by_id(user_id: str) -> Optional[User]:
    """Get user by ID."""
    return await User.get(user_id)


async def create_user(email: str, password: str, full_name: Optional[str] = None) -> User:
    """Create a new user."""
    existing = await get_user_by_email(email)
    if existing:
        raise ValueError("Email already registered")

    hashed_password = hash_password(password)
    user = User(
        email=email,
        hashed_password=hashed_password,
        full_name=full_name,
    )
    await user.insert()
    logger.info("Created new user: {}", email)
    return user


async def authenticate_user(email: str, password: str) -> Optional[User]:
    """Authenticate a user with email and password."""
    user = await get_user_by_email(email)
    if not user:
        return None
    if not verify_password(password, user.hashed_password):
        return None
    return user


async def update_last_login(user: User) -> None:
    """Update user's last login timestamp."""
    user.last_login = datetime.now(timezone.utc)
    await user.save()


class TokenBlacklist:
    """Simple in-memory token blacklist (use Redis in production)."""

    _blacklist: set[str] = set()

    @classmethod
    def add(cls, token: str) -> None:
        cls._blacklist.add(token)

    @classmethod
    def is_blacklisted(cls, token: str) -> bool:
        return token in cls._blacklist

    @classmethod
    def clear_expired(cls) -> None:
        pass