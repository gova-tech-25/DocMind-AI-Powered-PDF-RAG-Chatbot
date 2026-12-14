"""Cookie API security with isolated SQLite and deterministic session clocks."""

import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import logging
import secrets
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from app.sessions.http import CSRF_HEADER, HTTPS_COOKIE, LOCAL_COOKIE, SessionHTTPAdmission
from app.utils.logging import _CredentialLogFilter

URL = "/api/v1/session"
ORIGIN = "https://testserver"


class Clock:
    def __init__(self):
        self.now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    def __call__(self):
        return self.now
    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def api(tmp_path, monkeypatch):
    from app import main
    settings = main._settings
    monkeypatch.setattr(settings, "anonymous_session_db_path", str(tmp_path / "private/sessions.sqlite3"))
    monkeypatch.setattr(settings, "anonymous_session_allowed_origins", [ORIGIN, "https://front.test", "http://localhost"])
    monkeypatch.setattr(settings, "anonymous_session_allow_insecure_local", False)
    monkeypatch.setattr(settings, "cors_origins", ["https://evil.test"])
    async def noop(*args):
        pass
    monkeypatch.setattr(main, "init_database", noop)
    monkeypatch.setattr(main, "close_database", noop)
    monkeypatch.setattr(main, "_warm_embeddings", noop)
    monkeypatch.setattr(main, "warm_prompt_templates", lambda: None)
    app = main.create_application()
    clock = Clock()
    with ExitStack() as lifetime:
        http = lifetime.enter_context(TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 12345)))
        app.state.anonymous_sessions.clock = clock
        yield SimpleNamespace(http=http, app=app, settings=settings, clock=clock,
                              repo=app.state.anonymous_session_repository, close=lifetime.close)


def create(api):
    response = api.http.post(URL, headers={"Origin": ORIGIN})
    assert response.status_code == 201
    return response, api.http.cookies.get(HTTPS_COOKIE)


def mutation_headers(response, credential=None):
    headers = {"Origin": ORIGIN, CSRF_HEADER: response.json()["csrf_token"]}
    if credential:
        headers["Cookie"] = HTTPS_COOKIE + "=" + credential
    return headers


def test_creation_https_cookie_and_digest_only_storage(api):
    response, credential = create(api)
    header = response.headers["set-cookie"]
    assert header.startswith(HTTPS_COOKIE + "=")
    for attribute in ["HttpOnly", "Secure", "SameSite=lax", "Path=/"]:
        assert attribute in header
    assert "Domain=" not in header and "Max-Age=" not in header and "expires=" not in header.lower()
    assert set(response.json()) == {"status", "expires_at", "csrf_token"}
    assert credential not in response.text and response.json()["csrf_token"] != credential
    assert response.headers["cache-control"] == "no-store"
    with sqlite3.connect(api.repo.path) as db:
        assert credential not in "\n".join(db.iterdump())
    for p in api.repo.path.parent.iterdir():
        assert credential.encode() not in p.read_bytes()


def test_passive_refresh_and_existing_creation_preserve_session_without_cookie_reissue(api):
    first, credential = create(api)
    api.clock.advance(3599)
    for _ in range(3):
        restored = api.http.get(URL)
        assert restored.status_code == 200 and restored.json() == first.json()
        assert "set-cookie" not in restored.headers
    again = api.http.post(URL, headers=mutation_headers(first))
    assert again.status_code == 200 and again.json() == first.json()
    assert "set-cookie" not in again.headers and api.http.cookies.get(HTTPS_COOKIE) == credential
    with sqlite3.connect(api.repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 1


def test_activity_slides_server_deadline_without_cookie_expiry_or_reissue(api):
    first, credential = create(api)
    api.clock.advance(3599)
    renewed = api.http.post(URL + "/activity", headers=mutation_headers(first))
    assert renewed.status_code == 200 and "set-cookie" not in renewed.headers
    assert datetime.fromisoformat(renewed.json()["expires_at"]) == api.clock.now + timedelta(seconds=3600)
    api.clock.advance(2)
    assert api.http.get(URL).status_code == 200
    assert api.http.cookies.get(HTTPS_COOKIE) == credential


@pytest.mark.parametrize("action", ["restore", "activity", "create"])
def test_exact_boundary_expired_session_is_never_replaced_or_revived(api, action):
    first, credential = create(api)
    api.clock.advance(3600)
    if action == "restore":
        result = api.http.get(URL)
    else:
        result = api.http.post(URL + ("/activity" if action == "activity" else ""), headers=mutation_headers(first))
    assert result.status_code == 401 and result.headers["cache-control"] == "no-store"
    assert any("Max-Age=0" in h for h in result.headers.get_list("set-cookie"))
    with sqlite3.connect(api.repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 1
        assert db.execute("SELECT expired_at IS NOT NULL FROM anonymous_sessions").fetchone()[0] == 1
    # A second deliberate creation without the rejected cookie is required.
    created, fresh = create(api)
    assert fresh != credential and created.status_code == 201


def test_revoke_cookie_clear_cleanup_and_safe_repeated_stale_requests(api):
    first, credential = create(api)
    headers = mutation_headers(first, credential)
    result = api.http.delete(URL, headers=headers)
    assert result.status_code == 204 and result.content == b""
    clears = result.headers.get_list("set-cookie")
    assert len(clears) == 2 and all("Max-Age=0" in h and "Path=/" in h and "HttpOnly" in h for h in clears)
    assert any(h.startswith(HTTPS_COOKIE) and "Secure" in h for h in clears)
    assert api.http.delete(URL, headers=headers).status_code == 204  # Known revoked credential: idempotent.
    assert api.http.get(URL, headers={"Cookie": HTTPS_COOKIE + "=" + credential}).status_code == 401
    assert api.http.post(URL + "/activity", headers=headers).status_code == 401
    with sqlite3.connect(api.repo.path) as db:
        assert db.execute("SELECT revoked_at IS NOT NULL AND cleanup_state='pending' FROM anonymous_sessions").fetchone()[0] == 1


@pytest.mark.parametrize("path,method", [(URL, "POST"), (URL, "DELETE"), (URL + "/activity", "POST")])
@pytest.mark.parametrize("csrf", [None, "invalid", "unicode-\u00e9"])
def test_missing_or_invalid_csrf_denies_mutations_without_cookie_clear(api, path, method, csrf):
    first, _ = create(api)
    headers = {"Origin": ORIGIN}
    if csrf is not None:
        # Header transport requires latin-1/ASCII; a non-token ASCII sample covers format rejection.
        headers[CSRF_HEADER] = csrf.encode("unicode_escape").decode()
    response = api.http.request(method, path, headers=headers)
    assert response.status_code == 403 and "set-cookie" not in response.headers
    assert api.http.get(URL).json() == first.json()


def test_cross_session_csrf_rejected(api):
    a, _ = create(api)
    api.http.cookies.clear()
    b, _ = create(api)
    assert a.json()["csrf_token"] != b.json()["csrf_token"]
    assert api.http.post(URL + "/activity", headers=mutation_headers(a)).status_code == 403


@pytest.mark.parametrize("origin,site,status", [(None, None, 403), ("null", None, 403),
    ("https://testserver.evil", None, 403), ("https://evil.test", "same-site", 403),
    (ORIGIN, "cross-site", 403), (ORIGIN, "none", 403), (ORIGIN, "invalid", 403),
    (ORIGIN, None, 201), (ORIGIN, "same-origin", 201), ("https://front.test", "same-site", 201)])
def test_creation_bootstrap_origin_and_fetch_metadata(api, origin, site, status):
    headers = {}
    if origin is not None:
        headers["Origin"] = origin
    if site is not None:
        headers["Sec-Fetch-Site"] = site
    result = api.http.post(URL, headers=headers)
    assert result.status_code == status and result.headers["cache-control"] == "no-store"
    if status == 403:
        assert "set-cookie" not in result.headers


def test_get_origin_policy_and_separate_credentialed_cors(api):
    create(api)
    assert api.http.get(URL, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    for headers in [{"Origin": "https://evil.test"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}]:
        result = api.http.get(URL, headers=headers)
        assert result.status_code == 403 and "access-control-allow-origin" not in result.headers
    for origin, expected in [("https://front.test", 200), ("https://evil.test", 403)]:
        preflight = api.http.options(URL, headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                                  "Access-Control-Request-Headers": CSRF_HEADER})
        assert preflight.status_code == expected and preflight.headers["cache-control"] == "no-store"
        if expected == 200:
            assert preflight.headers["access-control-allow-origin"] == origin
            assert preflight.headers["access-control-allow-credentials"] == "true"
    result = api.http.get(URL, headers={"Origin": "https://front.test"})
    assert result.status_code == 200 and result.headers["access-control-allow-origin"] == "https://front.test"


@pytest.mark.parametrize("cookie,status", [(HTTPS_COOKIE + "=invalid", 401),
    (HTTPS_COOKIE + "=" + "A" * 43, 401),
    (HTTPS_COOKIE + "=" + "x" * 43, 401), (HTTPS_COOKIE + "=eyJ.fake.jwt", 401),
    (LOCAL_COOKIE + "=" + "x" * 43, 401), (HTTPS_COOKIE + "=a; " + HTTPS_COOKIE + "=b", 400),
    (HTTPS_COOKIE + "=a; " + LOCAL_COOKIE + "=b", 400)])
def test_fixation_malformed_unknown_and_duplicate_cookies(api, cookie, status):
    result = api.http.post(URL, headers={"Origin": ORIGIN, "Cookie": cookie})
    assert result.status_code == status
    with sqlite3.connect(api.repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 0


@pytest.mark.parametrize("headers", [[("Origin", ORIGIN), ("Origin", ORIGIN)],
    [("Origin", ORIGIN), (CSRF_HEADER, "a"), (CSRF_HEADER, "b")],
    [("Origin", ORIGIN), ("Cookie", "a=1"), ("Cookie", "b=2")]])
def test_duplicate_security_headers(api, headers):
    assert api.http.post(URL, headers=headers).status_code == 400


@pytest.mark.parametrize("suffix,headers,body,status", [("?session=private", {}, b"", 400),
    ("", {"Authorization": "Bearer account-jwt"}, b"", 400),
    ("", {"Content-Type": "application/json"}, b'{"credential":"private"}', 400),
    ("", {}, b"x" * 1025, 413)])
def test_no_url_header_or_body_credential_input(api, suffix, headers, body, status):
    result = api.http.post(URL + suffix, headers={"Origin": ORIGIN, **headers}, content=body)
    assert result.status_code == status and "private" not in result.text
    assert result.headers["cache-control"] == "no-store"


def test_http_development_cookie_explicit_opt_in_and_spoof_rejection(api, monkeypatch):
    result = api.http.post("http://localhost" + URL, headers={"Origin": "http://localhost", "X-Forwarded-Proto": "https"})
    assert result.status_code == 403
    monkeypatch.setattr(api.settings, "anonymous_session_allow_insecure_local", True)
    result = api.http.post("http://localhost" + URL, headers={"Origin": "http://localhost"})
    assert result.status_code == 201 and LOCAL_COOKIE in result.headers["set-cookie"]
    assert "Secure" not in result.headers["set-cookie"] and "HttpOnly" in result.headers["set-cookie"]
    assert api.http.post("http://remote.test" + URL, headers={"Origin": "http://localhost"}).status_code == 403
    async def remote_client():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app, client=("192.0.2.1", 123)), base_url="http://localhost") as http:
            return (await http.post(URL, headers={"Origin": "http://localhost"})).status_code
    assert api.http.portal.call(remote_client) == 403


def test_anonymous_cookie_and_csrf_never_grant_account_access(api):
    response, credential = create(api)
    for method, path, kwargs in [("GET", "/api/v1/documents/", {}), ("GET", "/api/v1/chats/", {}),
        ("POST", "/api/v1/documents/upload", {}), ("POST", "/api/v1/query/", {"json": {"question": "test"}})]:
        assert api.http.request(method, path, **kwargs).status_code == 404
    assert api.http.get("/api/v1/documents/", headers={"Authorization": "Bearer " + credential}).status_code == 404


def test_database_failure_is_503_and_does_not_claim_revocation_or_clear_cookie(api):
    response, credential = create(api)
    api.http.portal.call(api.repo.close)
    for method, path, headers in [("GET", URL, {}), ("DELETE", URL, mutation_headers(response)),
                                  ("POST", URL + "/activity", mutation_headers(response))]:
        failed = api.http.request(method, path, headers=headers)
        assert failed.status_code == 503 and "set-cookie" not in failed.headers
        assert failed.json()["detail"]["code"] == "session_store_unavailable"
    api.http.portal.call(api.repo.initialize)
    assert api.http.get(URL).status_code == 200 and api.http.cookies.get(HTTPS_COOKIE) == credential


def test_creation_activity_rate_and_expiration_do_not_bypass_limits(api):
    settings = api.settings.model_copy(update={"anonymous_session_creations_per_minute": 1, "anonymous_session_activities_per_minute": 1})
    ticks = [0.0]
    api.app.state.session_http_admission = SessionHTTPAdmission(settings, clock=lambda: ticks[0])
    first, _ = create(api)
    assert api.http.post(URL + "/activity", headers=mutation_headers(first)).status_code == 200
    assert api.http.post(URL + "/activity", headers=mutation_headers(first)).status_code == 429
    api.http.cookies.clear()
    limited = api.http.post(URL, headers={"Origin": ORIGIN})
    assert limited.status_code == 429 and limited.headers["retry-after"] == "60"
    ticks[0] = 60
    assert api.http.post(URL, headers={"Origin": ORIGIN}).status_code == 201


def test_concurrent_bootstrap_record_cap_is_atomic(api, monkeypatch):
    monkeypatch.setattr(api.settings, "anonymous_session_max_records", 2)
    async def run():
        async def one():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url=ORIGIN) as http:
                return (await http.post(URL, headers={"Origin": ORIGIN})).status_code
        return await asyncio.gather(*[one() for _ in range(5)])
    statuses = api.http.portal.call(run)
    assert statuses.count(201) == 2 and statuses.count(503) == 3
    with sqlite3.connect(api.repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 2


def test_record_cap_retains_revoked_metadata(api, monkeypatch):
    first, _ = create(api)
    assert api.http.delete(URL, headers=mutation_headers(first)).status_code == 204
    monkeypatch.setattr(api.settings, "anonymous_session_max_records", 1)
    result = api.http.post(URL, headers={"Origin": ORIGIN})
    assert result.status_code == 503 and result.json()["detail"]["code"] == "session_capacity"
    with sqlite3.connect(api.repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions WHERE revoked_at IS NOT NULL AND cleanup_state='pending'").fetchone()[0] == 1


def test_record_cap_serializes_distinct_repository_instances(api):
    from app.sessions.repository import SessionCapacityReached, SessionRepository
    from app.sessions.service import AnonymousSessionService
    async def run():
        other = SessionRepository(api.repo.path)
        await other.initialize()
        service = AnonymousSessionService(other, clock=api.clock)
        try:
            results = await asyncio.gather(api.app.state.anonymous_sessions.create(max_records=1),
                                           service.create(max_records=1), return_exceptions=True)
            assert sum(isinstance(r, SessionCapacityReached) for r in results) == 1
            assert sum(not isinstance(r, Exception) for r in results) == 1
        finally:
            await other.close()
    api.http.portal.call(run)


def test_nonwaiting_admission_and_capacity_recovery(api, monkeypatch):
    api.app.state.session_http_admission = SessionHTTPAdmission(api.settings.model_copy(update={"anonymous_session_max_requests": 2}))
    original = api.app.state.anonymous_sessions.create
    async def run():
        waiting, release = asyncio.Queue(), asyncio.Event()
        async def held(**kwargs):
            await waiting.put(True)
            await release.wait()
            return await original(**kwargs)
        monkeypatch.setattr(api.app.state.anonymous_sessions, "create", held)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url=ORIGIN) as http:
            tasks = [asyncio.create_task(http.post(URL, headers={"Origin": ORIGIN})) for _ in range(2)]
            try:
                for _ in tasks:
                    await asyncio.wait_for(waiting.get(), 2)
                denied = await http.post(URL, headers={"Origin": ORIGIN})
                assert denied.status_code == 503 and denied.headers["retry-after"] == "1"
            finally:
                release.set()
            assert all(r.status_code == 201 for r in await asyncio.gather(*tasks))
    api.http.portal.call(run)
    with api.app.state.session_http_admission.claim(), api.app.state.session_http_admission.claim():
        pass


def test_concurrent_restore_activity_and_revoke_no_stale_cookie_reissue(api):
    first, credential = create(api)
    headers = mutation_headers(first, credential)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url=ORIGIN, headers=headers) as http:
            restores = await asyncio.gather(*[http.get(URL) for _ in range(4)])
            assert all(r.status_code == 200 and "set-cookie" not in r.headers for r in restores)
            activity, revoke = await asyncio.gather(http.post(URL + "/activity"), http.delete(URL))
            assert activity.status_code in {200, 401} and revoke.status_code == 204
            if activity.status_code == 200:
                assert "set-cookie" not in activity.headers
    api.http.portal.call(run)
    assert api.http.get(URL).status_code == 401


def test_expiration_during_request_and_independent_cookie_jars(api, monkeypatch):
    first, credential = create(api)
    old = api.app.state.anonymous_sessions.renew_for_activity
    async def late(value):
        api.clock.advance(3600)
        return await old(value)
    monkeypatch.setattr(api.app.state.anonymous_sessions, "renew_for_activity", late)
    assert api.http.post(URL + "/activity", headers=mutation_headers(first)).status_code == 401
    api.http.cookies.clear()
    second, fresh = create(api)
    assert fresh != credential and second.json()["csrf_token"] != first.json()["csrf_token"]


@pytest.mark.parametrize("event", [{"type": "http", "path": URL, "headers": [(b"cookie", b"ANON_CANARY")], "query_string": b"ANON_CANARY"},
    {"type": "http.response.start", "headers": [(b"set-cookie", b"ANON_CANARY")]},
    {"type": "http.response.body", "body": b'{"csrf_token":"ANON_CANARY"}'}])
def test_cookie_and_csrf_asgi_trace_redaction(event):
    record = logging.LogRecord("uvicorn.asgi", logging.DEBUG, "", 0, "ASGI %s", (event,), None)
    assert _CredentialLogFilter().filter(record)
    assert "ANON_CANARY" not in record.getMessage()


@pytest.mark.parametrize("origin", ["*", "null", "https://example.test/", "https://user:password@example.test", "https://example.test?x=1"])
def test_session_origins_are_exact_and_credential_safe(origin):
    from app.config import Settings
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Settings(anonymous_session_allowed_origins=[origin])
