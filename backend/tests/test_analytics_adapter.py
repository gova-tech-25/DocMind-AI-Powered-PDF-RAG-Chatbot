from asyncio import Event, create_task, gather
from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest

from app.research import analytics_adapter as adapter
from app.research.dashboard import summarize
from app.research.dashboard_contract import DashboardBenchmarks, WeeklyMetrics

ORIGIN = "https://research.test"
START = date(2026, 12, 7)
END = date(2026, 12, 14)


def report():
    return summarize([
        ("operation.outcome", "query", 0, 106), ("operation.outcome", "query", 2, 25),
        ("operation.outcome", "upload", 0, 45), ("operation.outcome", "index", 0, 15),
        ("query.e2e_ms", "retrieval", 4, 50), ("query.e2e_ms", "generation", 6, 101),
        ("query.prompt_tokens", "exact_local", 2, 5), ("query.prompt_tokens", "estimated", 3, 87),
    ], "latest", START, END)


@asynccontextmanager
async def client():
    app = FastAPI()
    app.include_router(adapter.analytics_router(SimpleNamespace(
        research_analytics_origin=ORIGIN, research_analytics_socket="/fixture/private/metrics.sock",
    )), prefix="/api/v1")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as value:
        yield value


def test_default_openapi_stays_closed(monkeypatch):
    from app import main

    assert not main._settings.research_analytics_enabled
    baseline = set(main.create_application().openapi()["paths"])
    assert not any("/research/" in path for path in baseline)
    monkeypatch.setattr(main._settings, "research_analytics_enabled", True)
    monkeypatch.setattr(main._settings, "research_analytics_origin", ORIGIN)
    monkeypatch.setattr(main._settings, "research_analytics_socket", "/fixture/private/metrics.sock")
    assert set(main.create_application().openapi()["paths"]) - baseline == {
        "/api/v1/research/weekly", "/api/v1/research/benchmarks",
    }


@pytest.mark.parametrize("url,headers", [
    ("/api/v1/research/weekly", {"Origin": "https://other.test"}),
    ("/api/v1/research/weekly", {"Host": "other.test", "X-Forwarded-Host": "research.test"}),
    ("/api/v1/research/benchmarks", {"Sec-Fetch-Site": "same-site"}),
    ("http://research.test/api/v1/research/weekly", {"X-Forwarded-Proto": "https"}),
])
async def test_origin_and_host_guards_before_socket(monkeypatch, url, headers):
    async def read(*_):
        pytest.fail("Unapproved origin reached socket")

    monkeypatch.setattr(adapter, "_read", read)
    async with client() as session:
        response = await session.get(url, headers=headers)
    assert response.status_code == 403 and response.headers["cache-control"] == "no-store"


async def test_fixed_routes_and_no_user_parameters(monkeypatch):
    calls = []

    async def read(path, endpoint, params):
        calls.append((path.name, endpoint, params))
        if endpoint == "/v1/metrics":
            return WeeklyMetrics(storage="disabled", window=params["week"]).model_dump_json()
        return DashboardBenchmarks(storage="disabled").model_dump_json()

    monkeypatch.setattr(adapter, "_read", read)
    async with client() as session:
        for query in ("week=latest&week=previous", "week=rolling", "sql=PRIVATE_INPUT", "week=previous%20"):
            response = await session.get("/api/v1/research/weekly?" + query)
            assert response.status_code == 422 and "PRIVATE_INPUT" not in response.text
        assert (await session.get("/api/v1/research/benchmarks?profile=dense-r51")).status_code == 422
        assert (await session.post("/api/v1/research/weekly")).status_code == 405
        assert (await session.get("/api/v1/research/events")).status_code == 404
        assert (await session.get("/v1/metrics")).status_code == 404
        for week in ("latest", "previous", "two_weeks_back", "three_weeks_back"):
            response = await session.get("/api/v1/research/weekly", params={"week": week},
                                         headers={"Cookie": "synthetic=disposable"})
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert (await session.get("/api/v1/research/benchmarks")).status_code == 200
    assert calls == [("metrics.sock", "/v1/metrics", {"week": week})
                     for week in ("latest", "previous", "two_weeks_back", "three_weeks_back")] + [
                         ("metrics.sock", "/v1/benchmarks", None),
                     ]


@pytest.mark.parametrize("injection", ["extra", "suppressed", "lag_window", "token_complement", "precise_count"])
async def test_invalid_release_is_never_forwarded(monkeypatch, injection):
    baseline = report().model_dump(mode="json")
    if injection == "extra":
        baseline["raw_event"] = "PRIVATE_INPUT"
    elif injection == "suppressed":
        baseline["volumes"][1]["samples"] = {"lower": 20, "upper": 39}
    elif injection == "lag_window":
        baseline["window"] = "previous"
    elif injection == "token_complement":
        target = next(item for item in baseline["distributions"] if item["metric"] == "prompt_tokens")
        target["status"] = "unavailable"
    else:
        baseline["volumes"][0]["samples"] = {"lower": 131, "upper": 131}

    async def read(*_):
        import json

        return json.dumps(baseline)

    monkeypatch.setattr(adapter, "_read", read)
    async with client() as session:
        response = await session.get("/api/v1/research/weekly")
    assert response.status_code == 503 and "PRIVATE_INPUT" not in response.text


async def test_valid_release_preserves_ranges_and_suppression(monkeypatch):
    baseline = report()

    async def read(*_):
        return baseline.model_dump_json()

    monkeypatch.setattr(adapter, "_read", read)
    async with client() as session:
        response = await session.get("/api/v1/research/weekly")
    assert response.status_code == 200
    assert WeeklyMetrics.model_validate(response.json()) == baseline
    assert next(row for row in baseline.volumes if row.metric == "index_volume").status == "suppressed"
    assert next(row for row in baseline.distributions if row.metric == "query_elapsed").p50.upper >= 25


async def test_timeout_and_concurrency_do_not_queue(monkeypatch):
    ready = Event()
    calls = []

    async def read(*_):
        calls.append(None)
        if len(calls) == 2:
            ready.set()
        await Event().wait()

    monkeypatch.setattr(adapter, "_read", read)
    async with client() as session:
        waiting = [create_task(session.get("/api/v1/research/weekly")) for _ in range(2)]
        await ready.wait()
        assert (await session.get("/api/v1/research/benchmarks")).status_code == 503
        assert [item.status_code for item in await gather(*waiting)] == [503, 503]
    assert len(calls) == 2


async def test_oversized_socket_stream_rejects_and_does_not_forward_browser_headers(monkeypatch):
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * adapter.MAX_BYTES
            yield b"x"

    async def upstream(request):
        assert request.url.path == "/v1/metrics"
        assert request.url.params["week"] == "previous"
        assert "cookie" not in request.headers and "x-visitor" not in request.headers
        return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=Body())

    monkeypatch.setattr(adapter, "_verify_socket", lambda _path: None)
    monkeypatch.setattr(adapter.httpx, "AsyncHTTPTransport", lambda **_options: httpx.MockTransport(upstream))
    async with client() as session:
        response = await session.get("/api/v1/research/weekly?week=previous",
                                     headers={"Cookie": "synthetic=disposable", "X-Visitor": "PRIVATE_INPUT"})
    assert response.status_code == 503 and "PRIVATE_INPUT" not in response.text
