"""Opt-in, fixed-route HTTPS adapter for the private research release."""

import asyncio
from contextlib import aclosing
import os
from pathlib import Path
import stat
import sys
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
import httpx

from app.research.analytics_release import benchmark_release, weekly_release
from app.research.dashboard import WINDOWS
from app.research.dashboard_contract import DashboardBenchmarks, WeeklyMetrics

MAX_BYTES = 64 * 1024
TIMEOUT_SECONDS = 0.75
MAX_ACTIVE = 2
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _configuration(settings):
    origin = settings.research_analytics_origin or ""
    try:
        address = urlsplit(origin)
        port = address.port
    except ValueError:
        raise RuntimeError("Configure the analytics adapter with an exact HTTPS origin") from None
    socket = Path(settings.research_analytics_socket or "")
    if (sys.platform != "linux" or address.scheme != "https" or not address.hostname
            or address.username is not None or origin != f"https://{address.netloc}"
            or origin != origin.lower() or any(char.isspace() or char in "*\\?#" for char in origin)
            or port == 0 or not socket.is_absolute() or socket.name != "metrics.sock" or ".." in socket.parts):
        raise RuntimeError("Configure Linux analytics with an exact HTTPS origin and absolute private metrics socket")
    return origin, address.netloc, socket


def _verify_socket(path):
    parent = path.parent.stat()
    entry = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(parent.st_mode)
            or not stat.S_ISSOCK(entry.st_mode) or stat.S_IMODE(parent.st_mode) != 0o700
            or stat.S_IMODE(entry.st_mode) != 0o600 or entry.st_uid != os.getuid() or parent.st_uid != os.getuid()):
        raise ValueError("Private analytics socket unavailable")


async def _read(socket, path, params):
    _verify_socket(socket)
    transport = httpx.AsyncHTTPTransport(uds=str(socket), trust_env=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost", trust_env=False,
                                 follow_redirects=False, timeout=TIMEOUT_SECONDS) as client:
        async with client.stream("GET", path, params=params, headers={
            "Accept": "application/json", "Accept-Encoding": "identity",
        }) as upstream:
            if (upstream.status_code != 200 or upstream.headers.get("content-encoding", "identity") != "identity"
                    or upstream.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"):
                raise ValueError("Private analytics release unavailable")
            data = bytearray()
            async with aclosing(upstream.aiter_raw()) as chunks:
                async for chunk in chunks:
                    if len(data) + len(chunk) > MAX_BYTES:
                        raise ValueError("Private analytics release exceeds bounds")
                    data.extend(chunk)
            return data


def analytics_router(settings):
    origin, host, socket = _configuration(settings)
    router = APIRouter(prefix="/research", tags=["anonymous research analytics"])
    permits = asyncio.BoundedSemaphore(MAX_ACTIVE)

    def rejected(code, detail):
        return JSONResponse({"detail": detail}, status_code=code, headers=NO_STORE)

    def allowed(request):
        origins = request.headers.getlist("origin")
        sites = request.headers.getlist("sec-fetch-site")
        return (request.url.scheme == "https" and request.headers.getlist("host") == [host]
                and (not origins or origins == [origin])
                and (not sites or sites in (["same-origin"], ["none"]))
                and "authorization" not in request.headers)

    async def fetch(response, path, schema, validate, params=None):
        if permits.locked():
            return rejected(503, "Research analytics is temporarily unavailable")
        async with permits:
            try:
                async with asyncio.timeout(TIMEOUT_SECONDS):
                    data = await _read(socket, path, params)
                    response.headers.update(NO_STORE)
                    return validate(schema.model_validate_json(data, strict=True))
            except (OSError, ValueError, ArithmeticError, httpx.HTTPError):
                return rejected(503, "Research analytics is temporarily unavailable")

    @router.get("/weekly", response_model=WeeklyMetrics, openapi_extra={"parameters": [{
        "name": "week", "in": "query", "required": False, "schema": {"type": "string", "enum": list(WINDOWS)},
    }]})
    async def weekly(request: Request, response: Response):
        if not allowed(request):
            return rejected(403, "Research analytics is unavailable for this origin")
        query = request.scope["query_string"]
        week = next((preset for preset in WINDOWS if query == f"week={preset}".encode()), None) if query else "latest"
        if week is None:
            return rejected(422, "Invalid reporting window")
        return await fetch(response, "/v1/metrics", WeeklyMetrics,
                           lambda value: weekly_release(value, week), {"week": week})

    @router.get("/benchmarks", response_model=DashboardBenchmarks)
    async def benchmarks(request: Request, response: Response):
        if not allowed(request):
            return rejected(403, "Research analytics is unavailable for this origin")
        if request.scope["query_string"]:
            return rejected(422, "Benchmark filters are unavailable")
        return await fetch(response, "/v1/benchmarks", DashboardBenchmarks, benchmark_release)

    return router
