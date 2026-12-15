import asyncio
from contextlib import asynccontextmanager
from datetime import date
import sys
from threading import Event
from uuid import uuid4

import httpx
import pytest

from app.research import dashboard
from app.research.benchmark_catalog import result_keys
from app.research.benchmark_eval import result
from app.research.benchmark_store import BenchmarkStore, PACKAGES
from app.research.dashboard_contract import DashboardBenchmarks, WeeklyMetrics
from app.research.session_metrics import SessionQueryMetrics, TemporaryQueryMetrics
from app.research.store import DATABASE_NAME, open_store

DAY = (date(2026, 12, 15) - dashboard.EPOCH).days
CAPABILITY = object()


def private_app(root):
    return dashboard.dashboard_app(root, socket_capability=CAPABILITY)


@asynccontextmanager
async def client_for(app, *, socket=True):
    async def transport(scope, receive, send):
        if socket:
            scope["docmind.private_metrics"] = CAPABILITY
        await app(scope, receive, send)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=transport),
                                 base_url="http://verification") as client:
        yield client


@pytest.fixture
def root(tmp_path, monkeypatch):
    if sys.platform != "linux":
        pytest.skip("Private research storage is supported on Linux")
    directory = tmp_path / "research"
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(dashboard, "utc_day", lambda: DAY)
    return directory


def test_nonoverlapping_fixed_weeks_and_calendar_sealing():
    a = dashboard.week_bounds(DAY - 2, "latest")
    b = dashboard.week_bounds(DAY - 2, "previous")
    assert a == (date(2026, 12, 7), date(2026, 12, 14))
    assert b[1] == a[0]
    assert dashboard.week_bounds(DAY - 3, "latest") == b


def test_sparse_cells_suppress_entire_partition_and_token_complements():
    bins = [
        ("operation.outcome", "query", 0, 100),
        ("operation.outcome", "query", 1, 1),
        ("operation.outcome", "query", 2, 30),
        ("query.embed_ms", "retrieval", 2, 90),
        ("query.embed_ms", "generation", 3, 3),
        ("query.prompt_tokens", "estimated", 2, 93),
        ("query.prompt_tokens", "exact_local", 2, 2),
        ("admission.rejection", "index", 0, 30),
        ("admission.rejection", "query", 4, 8),
    ]
    start, end = dashboard.week_bounds(DAY - 2, "latest")
    report = dashboard.summarize(bins, "latest", start, end)
    higher_rare_count = [
        (metric, cohort, bucket, 19 if metric == "operation.outcome" and bucket == 1 else count)
        for metric, cohort, bucket, count in bins
    ]
    assert dashboard.summarize(higher_rare_count, "latest", start, end) == report
    assert report.volumes[0].samples is None and report.volumes[0].status == "suppressed"
    assert all(m.status == "suppressed" and m.numerator is None and m.denominator is None
               for m in report.rates[:3])
    hidden = [m for m in report.distributions if m.metric in {"query_embed", "prompt_tokens", "admission_rejections"}]
    assert len(hidden) == 5 and all(m.status == "suppressed" and not m.bins and m.samples is None for m in hidden)


def test_public_intervals_have_denominators_and_bucket_quantiles():
    bins = [("operation.outcome", "query", 0, 106), ("operation.outcome", "query", 2, 25),
            ("query.e2e_ms", "retrieval", 2, 64), ("query.e2e_ms", "generation", 5, 39),
            ("query.e2e_ms", "generation", -1, 20)]
    start, end = dashboard.week_bounds(DAY - 2, "latest")
    report = dashboard.summarize(bins, "latest", start, end)
    failure = next(m for m in report.rates if m.metric == "query_failure")
    assert (failure.denominator.lower, failure.denominator.upper) == (120, 158)
    assert failure.fraction.lower <= 25/131 <= failure.fraction.upper
    latency = next(m for m in report.distributions if m.metric == "query_elapsed")
    assert latency.unavailable_samples.lower == 20
    assert latency.samples.lower <= 103 <= latency.samples.upper
    assert latency.p50.lower <= 5 < latency.p50.upper
    assert latency.p95.lower <= 50 < latency.p95.upper
    assert latency.bins[0].count.lower == latency.bins[0].count.upper == 0
    assert next(m for m in report.distributions if m.metric == "query_embed").status == "unavailable"


async def test_storage_disabled_empty_locked_and_private_transport(root):
    async with client_for(private_app(None), socket=False) as client:
        assert (await client.get("/v1/metrics")).status_code == 404
        assert (await client.get("/v1/metrics", headers={"X-Forwarded-For": "127.0.0.1",
                                                         "X-DocMind-Private-Metrics": "true"})).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
    async with client_for(private_app(None)) as client:
        assert (await client.get("/v1/metrics")).json()["storage"] == "disabled"
    async with client_for(private_app(root)) as client:
        assert (await client.get("/v1/metrics")).json()["storage"] == "empty"
        assert not (root / DATABASE_NAME).exists()
        with open_store(root) as store:
            assert (await client.get("/v1/metrics")).json()["storage"] == "empty"
            store._db.execute("BEGIN EXCLUSIVE")
            try:
                assert (await client.get("/v1/metrics")).json()["storage"] == "unavailable"
            finally:
                store._db.execute("ROLLBACK")
    root.chmod(0o755)
    async with client_for(private_app(root)) as client:
        assert (await client.get("/v1/metrics")).json()["storage"] == "unavailable"


async def test_only_sealed_week_query_filters_and_bounded_payload(root):
    old = DAY - 3
    with open_store(root) as store:
        store._db.execute("UPDATE research_meta SET current_day=?", (DAY,))
        store._db.executemany("INSERT INTO operational_daily_cell VALUES (?,?,?,?,?,?)", [
            (old, 1, "operation.outcome", "query", 0, 25),
            (old, 1, "operation.outcome", "query", 2, 21),
            (DAY - 1, 1, "operation.outcome", "query", 1, 3),
        ])
        async with client_for(private_app(root)) as client:
            response = await client.get("/v1/metrics")
            public = WeeklyMetrics.model_validate(response.json())
            assert public.week_start_utc == date(2026, 12, 7)
            assert public.aggregation_cutoff_utc == date(2026, 12, 15)
            assert public.volumes[0].samples.lower == 40
            assert len(response.content) < 24_000 and response.headers["cache-control"] == "no-store"
            for query in ("week=private-input", "start=private-input", "week=latest&week=previous"):
                response = await client.get("/v1/metrics?" + query)
                assert response.status_code == 422 and "private-input" not in response.text
            assert (await client.get("/v1/benchmarks?run=private-input")).status_code == 422
            assert (await client.get("/v1/metrics?week=previous")).json()["storage"] == "empty"
            schema = (await client.get("/openapi.json")).json()
            assert set(schema["paths"]) == {"/v1/metrics", "/v1/benchmarks"}


async def test_benchmark_view_excludes_run_environment_and_asset_metadata(root):
    with open_store(root) as store:
        repository = BenchmarkStore(store)
        experiment = repository.create("grounding-r55")
        run = uuid4()
        assert repository.begin(experiment, run, git="2" * 40, dirty=True, git_source="declared",
                                source_hash=b"h"*32, python="3.13.18", arch="x86_64",
                                packages=dict.fromkeys(PACKAGES, "1.2.3"))
        results = tuple(result(metric, split, None if stratum == 6 else 0.0, 0 if stratum == 6 else 20,
                               k=k, stratum=stratum) for metric, split, k, stratum in sorted(result_keys("grounding-r55")))
        repository.finish(run, results)
        async with client_for(private_app(root)) as client:
            response = await client.get("/v1/benchmarks")
            view = DashboardBenchmarks.model_validate(response.json())
            assert view.profiles[0].method == "deterministic_fixture"
            scores = view.profiles[0].metrics
            assert any(score.value == 0 and score.status == "available" for score in scores)
            assert any(score.value is None and score.status == "unavailable" for score in scores)
            assert len(scores) == 12 and len(response.content) < 12_000
            for forbidden in (str(run), str(experiment), "222222222222", "manifest", "packages", "sqlite", "filename"):
                assert forbidden not in response.text


async def test_saturated_read_pool_returns_without_queueing(root, monkeypatch):
    release, started = Event(), Event()
    calls = []
    original = dashboard.load_week

    def held(db, week):
        calls.append(week)
        if len(calls) == 2:
            started.set()
        assert release.wait(5)
        return original(db, week)

    monkeypatch.setattr(dashboard, "load_week", held)
    with open_store(root):
        async with client_for(private_app(root)) as client:
            tasks = [asyncio.create_task(client.get("/v1/metrics")) for _ in range(2)]
            try:
                assert await asyncio.to_thread(started.wait, 3)
                assert (await asyncio.wait_for(client.get("/v1/metrics"), .5)).json()["storage"] == "unavailable"
            finally:
                release.set()
                await asyncio.gather(*tasks)
    assert len(calls) == 2


def test_temporary_cache_is_bounded_and_passive():
    now = 10
    cache = TemporaryQueryMetrics(clock=lambda: now, max_total=2, max_owner=1, max_age=30)
    value = SessionQueryMetrics(mode="retrieval", status="complete", end_to_end_ms=0, evidence_retrieved=0)
    cache.put("alpha", "one", "query", value)
    cache.put("alpha", "two", "query", value)
    cache.put("beta", "one", "query", value)
    assert cache.get("alpha", "one", "query") is None
    assert cache.get("alpha", "two", "query") == value
    now = 39
    assert cache.get("beta", "one", "query") == value
    now = 40
    assert cache.get("beta", "one", "query") is None
    cache.clear_owner("alpha")
    assert not cache.entries
