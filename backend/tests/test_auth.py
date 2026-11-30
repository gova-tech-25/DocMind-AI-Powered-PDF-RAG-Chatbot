"""JWT unit tests and session checks against an explicitly selected test API."""

import asyncio
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import bcrypt
import httpx
import pytest
from jose import jwt
from pydantic import ValidationError

from app.config import get_settings
from app.schemas.auth import LoginRequest, UserCreate
from app.services.auth_service import (
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)


def test_access_token_roundtrip():
    token = create_access_token("user123")
    payload = decode_token(token)
    assert payload["sub"] == "user123"
    assert payload["type"] == "access"


def test_refresh_token_type():
    token = create_refresh_token("user123")
    payload = decode_token(token)
    assert payload["sub"] == "user123"
    assert payload["type"] == "refresh"


def test_invalid_token_raises():
    with pytest.raises(ValueError):
        decode_token("not-a-real-token")


def test_registration_password_counts_utf8_bytes_and_preserves_legacy_login():
    email = "auth-policy@example.com"
    for password in ("short", "🚀" * 19):
        with pytest.raises(ValidationError):
            UserCreate(email=email, password=password)
    UserCreate(email=email, password="🚀" * 18)
    UserCreate(email=email, password="x" * 72)

    retained = "a" * 72
    legacy_password = retained + "legacy suffix"
    legacy_hash = bcrypt.hashpw(retained.encode(), bcrypt.gensalt()).decode()
    assert LoginRequest(email=email, password=legacy_password).password == legacy_password
    assert verify_password(legacy_password, legacy_hash)


@pytest.fixture
def auth_base_url():
    url = os.environ.get("DOCMIND_AUTH_TEST_URL")
    if not url:
        pytest.skip("DOCMIND_AUTH_TEST_URL must point to an isolated test API")
    return url.rstrip("/") + "/api/v1"


async def _register(client):
    credentials = {"email": f"session-{uuid4().hex}@example.com", "password": "TestOnly123!"}
    response = await client.post("/auth/register", json=credentials)
    assert response.status_code == 201, response.text
    return credentials, response.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def test_login_profile_and_duplicate_registration(auth_base_url):
    async with httpx.AsyncClient(base_url=auth_base_url) as client:
        credentials, registered = await _register(client)
        assert (await client.get("/auth/me")).status_code == 401
        profile = await client.get("/auth/me", headers=_bearer(registered["access_token"]))
        assert profile.status_code == 200
        assert profile.json()["email"] == credentials["email"]

        wrong = await client.post("/auth/login", json={**credentials, "password": "wrong-password"})
        assert wrong.status_code == 401
        assert "refresh_token" not in wrong.json()

        changed_case = {**credentials, "email": credentials["email"].upper()}
        duplicate = await client.post("/auth/register", json=changed_case)
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"] == "Email already registered"
        login = await client.post("/auth/login", json=changed_case)
        assert login.status_code == 200, login.text
        assert (await client.get("/auth/me", headers=_bearer(login.json()["access_token"]))).status_code == 200

        for password in ("short", "🚀" * 19):
            rejected = await client.post("/auth/register", json={
                "email": f"short-{uuid4().hex}@example.com", "password": password
            })
            assert rejected.status_code == 422


async def test_concurrent_duplicate_email_is_handled(auth_base_url):
    async with httpx.AsyncClient(base_url=auth_base_url) as client:
        email = f"race-{uuid4().hex}@example.com"
        results = await asyncio.gather(*(
            client.post("/auth/register", json={"email": address, "password": "TestOnly123!"})
            for address in (email, email.upper(), email)
        ))
        assert sorted(result.status_code for result in results) == [201, 409, 409]


async def test_refresh_is_atomic_and_logout_revokes_its_session(auth_base_url):
    async with httpx.AsyncClient(base_url=auth_base_url) as client:
        credentials, initial = await _register(client)
        other = await client.post("/auth/login", json=credentials)
        assert other.status_code == 200
        original = {"refresh_token": initial["refresh_token"]}

        results = await asyncio.gather(*(
            client.post("/auth/refresh", json=original) for _ in range(5)
        ))
        assert sorted(result.status_code for result in results) == [200, 401, 401, 401, 401]
        next_tokens = next(result.json() for result in results if result.status_code == 200)
        assert next_tokens["refresh_token"] != initial["refresh_token"]
        assert next_tokens["access_token"] != initial["access_token"]
        assert (await client.post("/auth/refresh", json=original)).status_code == 401
        profile = await client.get("/auth/me", headers=_bearer(next_tokens["access_token"]))
        assert profile.status_code == 200

        # Logout racing a rotation can still revoke the correct session.
        assert (await client.post("/auth/logout", json=original)).status_code == 200
        assert (await client.post("/auth/refresh", json={
            "refresh_token": next_tokens["refresh_token"],
        })).status_code == 401
        assert (await client.post("/auth/refresh", json={
            "refresh_token": other.json()["refresh_token"],
        })).status_code == 200


async def test_expired_access_and_invalid_refresh_are_rejected(auth_base_url):
    async with httpx.AsyncClient(base_url=auth_base_url) as client:
        _, tokens = await _register(client)
        subject = decode_token(tokens["access_token"])["sub"]
        expired_access = create_access_token(subject, timedelta(minutes=-5))
        assert (await client.get("/auth/me", headers=_bearer(expired_access))).status_code == 401
        assert (await client.post("/query/stream", json={"question": "hello"})).status_code == 401
        assert (await client.post(
            "/query/stream", headers=_bearer(expired_access), json={"question": "hello"}
        )).status_code == 401

        settings = get_settings()
        claims = decode_token(tokens["refresh_token"])
        expired_refresh = jwt.encode(
            {**claims, "exp": datetime.now(timezone.utc) - timedelta(minutes=5)},
            settings.secret_key, algorithm=settings.algorithm,
        )
        legacy_refresh = jwt.encode(
            {key: claims[key] for key in ("sub", "type", "exp")},
            settings.secret_key, algorithm=settings.algorithm,
        )
        for token in (expired_refresh, legacy_refresh, "invalid"):
            assert (await client.post("/auth/refresh", json={"refresh_token": token})).status_code == 401
        assert (await client.post(
            "/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )).status_code == 200


async def test_session_store_outage_fails_closed(monkeypatch):
    from pymongo.errors import ConnectionFailure

    from app.api.v1.auth import auth
    from app.main import app

    async def unavailable(_token):
        raise ConnectionFailure("internal test database detail")

    monkeypatch.setattr(auth, "rotate_session", unavailable)
    monkeypatch.setattr(auth, "revoke_session", unavailable)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for method in ("refresh", "logout"):
            response = await client.post(f"/api/v1/auth/{method}", json={"refresh_token": "test"})
            assert response.status_code == 503
            assert response.json() == {"detail": "Session service is temporarily unavailable"}
