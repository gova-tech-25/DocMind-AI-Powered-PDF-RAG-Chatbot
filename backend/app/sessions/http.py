"""Cookie/CSRF boundary and bounded HTTP admission, separate from lifecycle SQL."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import hmac
from ipaddress import ip_address
import math
import re
from threading import BoundedSemaphore, Lock
from time import monotonic

from fastapi import HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.config import Settings
from app.core.admission import BodyReader, declared_length
from app.sessions.service import credential_digest

HTTPS_COOKIE = "__Host-docmind_session"
LOCAL_COOKIE = "docmind_session_local"
CSRF_HEADER = "X-DocMind-CSRF"
QUERY_METRICS_HEADER = "X-DocMind-Query-Id"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def error(status: int, code: str, message: str, *, retry: int | None = None):
    return HTTPException(status, {"code": code, "message": message},
                         headers={"Retry-After": str(retry)} if retry else None)


class Bucket:
    """Global process-local token bucket; no IP/user/session-keyed cache."""
    def __init__(self, capacity: int, clock=monotonic):
        self.capacity = capacity
        self.clock = clock
        self.tokens = float(capacity)
        self.updated = clock()
        self.lock = Lock()

    def consume(self, code: str):
        with self.lock:
            now = self.clock()
            self.tokens = min(self.capacity, self.tokens + max(0, now - self.updated) * self.capacity / 60)
            self.updated = max(self.updated, now)
            if self.tokens < 1:
                raise error(429, code, "Session operation rate exceeded.",
                            retry=max(1, math.ceil((1 - self.tokens) * 60 / self.capacity)))
            self.tokens -= 1


class SessionHTTPAdmission:
    def __init__(self, settings: Settings, *, clock=monotonic):
        self.capacity = BoundedSemaphore(settings.anonymous_session_max_requests)
        self.creations = Bucket(settings.anonymous_session_creations_per_minute, clock)
        self.activities = Bucket(settings.anonymous_session_activities_per_minute, clock)

    @contextmanager
    def claim(self):
        if not self.capacity.acquire(blocking=False):
            raise error(503, "session_busy", "Session operations are busy.", retry=1)
        try:
            yield
        finally:
            self.capacity.release()


def cookie_name(request: Request) -> str:
    return HTTPS_COOKIE if request.url.scheme == "https" else LOCAL_COOKIE


def clear_cookie(response: Response):
    for name in (HTTPS_COOKIE, LOCAL_COOKIE):
        response.delete_cookie(name, path="/", secure=name == HTTPS_COOKIE, httponly=True, samesite="lax")


def issue_cookie(response: Response, request: Request, credential: str):
    # Browser-session cookie: no Max-Age/Expires to race the sliding server TTL.
    response.set_cookie(cookie_name(request), credential, path="/", secure=request.url.scheme == "https",
                        httponly=True, samesite="lax")


def cookie_credential(request: Request) -> str | None:
    headers = request.headers.getlist("cookie")
    found = []
    for header in headers:
        for part in header.split(";"):
            name, separator, value = part.strip().partition("=")
            if name in {HTTPS_COOKIE, LOCAL_COOKIE}:
                found.append((name, value if separator else ""))
    if len(headers) > 1 or len(found) > 1:
        raise error(400, "ambiguous_session_cookie", "Ambiguous session cookies.")
    if not found:
        return None
    name, value = found[0]
    if name != cookie_name(request) or credential_digest(value) is None:
        raise error(401, "session_invalid", "No active anonymous session.")
    return value


def csrf_token(settings: Settings, credential: str) -> str:
    digest = credential_digest(credential)
    if digest is None:
        raise error(401, "session_invalid", "No active anonymous session.")
    signature = hmac.digest(settings.secret_key.encode(), b"DocMind CSRF v1\0" + digest, "sha256")
    return base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")


def require_csrf(request: Request, settings: Settings, credential: str):
    supplied = request.headers.get(CSRF_HEADER, "")
    if not _TOKEN.fullmatch(supplied) or not hmac.compare_digest(csrf_token(settings, credential), supplied):
        raise error(403, "csrf_invalid", "A valid session CSRF token is required.")


async def require_empty_body(request: Request):
    length = declared_length(request.scope)
    if length:
        raise error(413 if length > 1024 else 400, "session_body_not_allowed", "Session operations do not accept a body.")
    reader = BodyReader(request.scope, request.receive, 1024, timeout=5)
    request._receive = reader
    async for chunk in request.stream():
        if chunk:
            raise error(400, "session_body_not_allowed", "Session operations do not accept a body.")


def validate_session_request(request: Request, settings: Settings):
    """Shared transport/origin/header policy; never consumes the request body."""
    for name in ("origin", "host", "sec-fetch-site", "sec-fetch-mode", "x-docmind-csrf"):
        if len(request.headers.getlist(name)) > 1:
            raise error(400, "invalid_headers", "Ambiguous request headers.")
    declared_length(request.scope)
    if request.url.scheme != "https":
        try:
            local = request.client is not None and ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        if not (settings.anonymous_session_allow_insecure_local and request.url.scheme == "http"
                and request.url.hostname in {"localhost", "127.0.0.1", "::1"} and local):
            raise error(403, "session_transport", "HTTPS is required for anonymous sessions.")
    origin = request.headers.get("origin")
    if origin is not None:
        if origin not in settings.anonymous_session_allowed_origins:
            raise error(403, "session_origin", "Session origin is not permitted.")
    elif request.method != "GET" or str(request.base_url.replace(path="/")).rstrip("/") not in settings.anonymous_session_allowed_origins:
        raise error(403, "session_origin", "A trusted Origin is required.")
    site = request.headers.get("sec-fetch-site")
    if site is not None and (site not in {"same-origin", "same-site"} or site == "same-site" and origin is None):
        raise error(403, "session_fetch_site", "Cross-site session operations are not permitted.")
    if "authorization" in request.headers:
        raise error(400, "session_request", "Use only the protected session cookie.")


class SessionBoundaryMiddleware:
    """Separate exact CORS policy, transport/origin checks and no-store responses.

    Trust only ASGI scheme/client normalized by the configured server proxy policy,
    never forwarded headers supplied directly by the request.
    """
    def __init__(self, app, settings: Settings):
        self.app = app
        self.settings = settings
        self.prefix = settings.api_v1_prefix.rstrip("/") + "/session"
        methods = ["GET", "POST", "DELETE"]
        if settings.anonymous_conversations_enabled:
            methods.extend(["PATCH", "PUT"])
        self.cors = CORSMiddleware(self._without_parent_cors, allow_origins=settings.anonymous_session_allowed_origins,
                                   allow_credentials=True, allow_methods=methods,
                                   allow_headers=[CSRF_HEADER, QUERY_METRICS_HEADER] if settings.anonymous_query_enabled
                                   else [CSRF_HEADER], max_age=0)

    async def _without_parent_cors(self, scope, receive, send):
        async def filtered(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [(k, v) for k, v in message.get("headers", [])
                                                   if not k.lower().startswith(b"access-control-")]}
            await send(message)
        await self.app(scope, receive, filtered)

    def _validate(self, request: Request):
        validate_session_request(request, self.settings)
        if not request.scope.get("query_string"):
            return
        path = request.url.path
        document_listing = (self.settings.anonymous_pdf_enabled and request.method == "GET"
                            and path.rstrip("/") == self.prefix + "/documents")
        if document_listing:
            return
        if self.settings.anonymous_conversations_enabled and request.method == "GET":
            conversations = self.prefix + "/conversations"
            target = re.escape(conversations) + r"/chat_[0-9a-f]{32}"
            allowed = set()
            if path == conversations:
                allowed = {"after", "limit"}
            elif re.fullmatch(target + "/messages", path):
                allowed = {"after", "limit", "latest", "before"}
            elif self.settings.anonymous_query_enabled and re.fullmatch(target + "/documents", path):
                allowed = {"for_query"}
            params = request.query_params
            if allowed and set(params) <= allowed and len(params.multi_items()) == len(params):
                return
        raise error(400, "session_request", "Use only the protected session cookie.")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        root = scope.get("root_path", "")
        if root and path.startswith(root + "/"):
            path = path[len(root):]
        if not (path == self.prefix or path.startswith(self.prefix + "/")):
            return await self.app(scope, receive, send)

        async def no_store(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in {b"cache-control", b"pragma", b"expires"}]
                headers.extend([(b"cache-control", b"no-store"), (b"pragma", b"no-cache"), (b"expires", b"0")])
                message = {**message, "headers": headers}
            await send(message)
        request = Request(scope)
        try:
            self._validate(request)
        except HTTPException as exc:
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
            origin = request.headers.get("origin")
            if origin in self.settings.anonymous_session_allowed_origins:
                response.headers.update({"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true", "Vary": "Origin"})
            return await response(scope, receive, no_store)
        await self.cors(scope, receive, no_store)
