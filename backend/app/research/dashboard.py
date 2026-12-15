"""Private Unix-socket API for sealed weekly statistics and curated benchmarks."""

import argparse
import asyncio
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date, timedelta
import os
from pathlib import Path
import socket
import signal
import sqlite3
import stat
import sys
from threading import BoundedSemaphore
from time import monotonic

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse

from app.config import default_session_database
from app.research.benchmark_catalog import PROFILES, SPLITS, registered_manifest, result_keys
from app.research.contract import CONTRACT_VERSION, DURATION_EDGES_MS, METRICS, utc_day
from app.research.dashboard_contract import (
    BenchmarkMetric, BenchmarkSummary, Bin, Count, DashboardBenchmarks, Distribution, Range, Rate, Volume,
    WeeklyMetrics, Window,
)
from app.research.schema import APPLICATION_ID, SCHEMA_VERSION
from app.research.store import DATABASE_NAME, ResearchUnavailable, _validate_files, _validate_root

MIN_COHORT = 20
READ_BUDGET = 0.075
MAX_WEEK_ROWS = 4096
WINDOWS = ("latest", "previous", "two_weeks_back", "three_weeks_back")
EPOCH = date(1970, 1, 1)
COUNTERS = ("complete", "cancelled", "failed", "rejected", "replayed")
TOKEN_METHODS = ("exact_local", "exact_provider", "estimated")
TOKEN_EDGES = (0, 1, 128, 512, 1024, 2048, 4096, 8192)
LATENCIES = {
    "index.parse_ms": "index_parse", "index.chunk_ms": "index_chunk", "index.embed_ms": "index_embed",
    "index.publish_ms": "index_publish", "index.e2e_ms": "index_elapsed", "query.embed_ms": "query_embed",
    "query.retrieve_ms": "query_retrieve", "query.context_ms": "query_context",
    "query.generation_ms": "query_generation", "query.validation_ms": "query_validation",
    "query.first_response_ms": "query_first_response", "query.e2e_ms": "query_elapsed",
    "query.provider_first_nonempty_ms": "provider_first_output",
}


def bounds(n):
    if n == 0:
        return Count(lower=0, upper=0)
    lo = n // MIN_COHORT * MIN_COHORT
    return Count(lower=lo, upper=lo + MIN_COHORT - 1)


def sum_bounds(items):
    items = tuple(items)
    return Count(lower=sum(c.lower for c in items), upper=sum(c.upper for c in items))


def availability(values):
    if any(0 < value < MIN_COHORT for value in values):
        return "suppressed"
    return "available" if any(values) else "unavailable"


def distribution(metric, dimension, unit, counts, labels, intervals=(), *, family_status=None):
    status = family_status or availability(counts.values())
    present = [counts[idx] for idx in range(len(labels))]
    if status != "available" or not any(present):
        return Distribution(metric=metric, dimension=dimension, unit=unit,
                            status="suppressed" if status == "suppressed" else "unavailable")
    bins = [Bin(label=label, bounds=intervals[i] if intervals else None, count=bounds(present[i]))
            for i, label in enumerate(labels)]
    samples = sum_bounds(bin.count for bin in bins)

    def percentile(percent):
        candidates = [bin for bin in bins if bin.count.lower]
        rank_low = (samples.lower * percent + 99) // 100
        rank_high = (samples.upper * percent + 99) // 100
        running_low = running_high = 0
        lo = None
        for bin in candidates:
            running_low += bin.count.lower
            running_high += bin.count.upper
            if lo is None and running_high >= rank_low:
                lo = bin.bounds.lower
            if running_low >= rank_high:
                return Range(lower=lo, upper=bin.bounds.upper)
        return Range(lower=lo, upper=candidates[-1].bounds.upper)

    return Distribution(metric=metric, dimension=dimension, unit=unit, status="available", samples=samples,
                        unavailable_samples=bounds(counts[-1]), bins=bins,
                        p50=percentile(50) if unit == "milliseconds" else None,
                        p95=percentile(95) if unit == "milliseconds" else None)


def rate(metric, group, selected, status):
    numerator = sum_bounds(c for i, c in enumerate(group) if i in selected)
    complement = sum_bounds(c for i, c in enumerate(group) if i not in selected)
    # R61 requires independent support on both sides of a published rate.
    if status != "available" or min(numerator.lower, complement.lower) < MIN_COHORT:
        return Rate(metric=metric, status="unavailable" if status == "unavailable" else "suppressed")
    return Rate(metric=metric, status="available", numerator=numerator, denominator=sum_bounds(group),
                fraction=Range(lower=numerator.lower / (numerator.lower + complement.upper),
                                upper=numerator.upper / (numerator.upper + complement.lower)))


def week_bounds(sealed_day, window):
    # A whole week ends before the first day that still accepts observations.
    first_open = EPOCH + timedelta(days=sealed_day + 1)
    end = first_open - timedelta(days=first_open.weekday() + 7 * WINDOWS.index(window))
    return end - timedelta(days=7), end


def summarize(rows, week, start, end):
    cells = Counter({(metric, cohort, bucket): count for metric, cohort, bucket, count in rows})

    def collect(metric, cohort=None):
        result = Counter()
        for (name, scope, bucket), count in cells.items():
            if name == metric and (cohort is None or cohort == scope):
                result[bucket] += count
        return result

    volumes, rates, histograms = [], [], []
    for operation in ("query", "index", "upload"):
        values = collect("operation.outcome", operation)
        state = availability(values.values())
        group = [bounds(values[i]) for i in range(len(COUNTERS))]
        volumes.append(Volume(metric=f"{operation}_volume", status=state,
                              samples=sum_bounds(group) if state == "available" else None))
        if operation == "query":
            rates.extend(rate(key, group, chosen, state) for key, chosen in (
                ("query_completion", {0, 4}), ("query_cancellation", {1}), ("query_failure", {2})))
    for source, key, selected in (("query.answer_status", "generation_abstention", {4}),
                                  ("admission.decision", "initial_admission_rejection", {1})):
        values = collect(source)
        rates.append(rate(key, [bounds(values[i]) for i in range(len(METRICS[source][1]))],
                          selected, availability(values.values())))

    def numeric(key, dimension, unit, samples, edges, family=None):
        intervals = [Range(lower=lo, upper=edges[i + 1] if i + 1 < len(edges) else None)
                     for i, lo in enumerate(edges)]
        return distribution(key, dimension, unit, samples, [str(i) for i in edges], intervals, family_status=family)

    for source, key in LATENCIES.items():
        histograms.append(numeric(key, "all", "milliseconds", collect(source), DURATION_EDGES_MS))
    for kind in ("prompt", "output"):
        name = f"query.{kind}_tokens"
        all_bins = [values for (metric, _, _), values in cells.items() if metric == name]
        family = "suppressed" if availability(all_bins) == "suppressed" else None
        for method in TOKEN_METHODS:
            histograms.append(numeric(f"{kind}_tokens", method, "tokens", collect(name, method), TOKEN_EDGES, family))
    for metric, key in (("query.evidence_retrieved_count", "retrieved_evidence"),
                        ("query.evidence_in_prompt_count", "prompt_evidence")):
        histograms.append(distribution(key, "all", "chunks", collect(metric), [str(i) for i in range(5)]))
    histograms.append(distribution("admission_rejections", "all", "operations", collect("admission.rejection"),
                                   METRICS["admission.rejection"][1]))
    return WeeklyMetrics(storage="available" if cells else "empty", window=week, week_start_utc=start,
                         week_end_exclusive_utc=end, aggregation_cutoff_utc=end + timedelta(days=1),
                         volumes=volumes, rates=rates, distributions=histograms)


@contextmanager
def read_research(root):
    protected = (Path(os.environ.get("ANONYMOUS_SESSION_DB_PATH", default_session_database())).parent,
                 Path(os.environ.get("ANONYMOUS_PDF_ROOT", "./pdfs")), Path(os.environ.get("UPLOAD_DIR", "./uploads")),
                 Path(os.environ.get("CHROMA_PERSIST_DIR", "./vectorstore")))
    _validate_root(root, protected)
    _validate_files(root)
    path = root / DATABASE_NAME
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.025, autocommit=True)) as db:
        deadline = monotonic() + READ_BUDGET
        db.set_progress_handler(lambda: int(monotonic() >= deadline), 2000)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if (db.execute("PRAGMA user_version").fetchone() != (SCHEMA_VERSION,)
                or db.execute("PRAGMA application_id").fetchone() != (APPLICATION_ID,)):
            raise ResearchUnavailable("Research storage is unavailable")
        yield db


def load_week(db, week):
    watermark = db.execute("SELECT current_day FROM research_meta WHERE singleton=1").fetchone()[0]
    if watermark < 0:
        return WeeklyMetrics(storage="empty", window=week)
    start, end = week_bounds(min(utc_day(), watermark) - 2, week)
    rows = db.execute(
        "SELECT metric,cohort,bucket,sum(count) FROM operational_daily_cell WHERE contract=? AND day>=? AND day<? "
        "GROUP BY metric,cohort,bucket LIMIT ?", (CONTRACT_VERSION, (start-EPOCH).days, (end-EPOCH).days, MAX_WEEK_ROWS+1),
    ).fetchall()
    if len(rows) > MAX_WEEK_ROWS:
        raise ResearchUnavailable("Weekly aggregate exceeds supported bounds")
    return summarize(rows, week, start, end)


def load_benchmarks(db):
    profiles = []
    for name in PROFILES:
        metadata, manifest = registered_manifest(name)
        # Restrict to recent approved completed runs. Neither run IDs nor code or asset hashes escape.
        record = db.execute(
            "SELECT r.result_id FROM benchmark_run r JOIN benchmark_experiment e USING(experiment_id) "
            "JOIN experiment_config c ON c.config_id=(SELECT config_id FROM experiment_run WHERE run_id=r.result_id) "
            "WHERE r.status='complete' AND e.profile=? AND e.dataset_manifest=? AND c.stack=1 "
            "ORDER BY r.finished_minute DESC,r.id DESC LIMIT 1", (name, manifest),
        ).fetchone()
        if record is None:
            continue
        metrics = []
        approved = result_keys(name)
        rows = db.execute(
            "SELECT metric,split,k,stratum,value,denominator,coverage,method FROM experiment_result WHERE run_id=? "
            "ORDER BY metric,split,k,stratum LIMIT 57", record,
        ).fetchall()
        if {(row[0], row[1], row[2], row[3]) for row in rows} != approved:
            raise ResearchUnavailable("Benchmark summary shape is invalid")
        for metric, split, k, stratum, value, n, coverage, method in rows:
            if method != "deterministic" or (stratum == 6 and (value is not None or n != 0)):
                raise ResearchUnavailable("Benchmark summary provenance is invalid")
            metrics.append(BenchmarkMetric(metric=metric, split=SPLITS[split], k=k, stratum=stratum,
                                           unit="milliseconds" if metric == "retrieval_latency_ms" else "fraction",
                                           status="unavailable" if value is None else "available", value=value,
                                           denominator=n, coverage=coverage))
        profiles.append(BenchmarkSummary(profile=name, dataset_versions=list(metadata["versions"]),
                                         evaluator=metadata["evaluator"], metrics=metrics))
    return DashboardBenchmarks(storage="available" if profiles else "empty", profiles=profiles)


def dashboard_app(root, *, socket_capability=None):
    """The main public application does not mount this factory."""
    app = FastAPI(title="DocMind private research metrics", version="1", docs_url=None, redoc_url=None)
    permits = BoundedSemaphore(2)

    @app.middleware("http")
    async def private_transport(request, call_next):
        if socket_capability is None or request.scope.get("docmind.private_metrics") is not socket_capability:
            return JSONResponse({"detail": "Not found"}, status_code=404)
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        return result

    @app.exception_handler(RequestValidationError)
    async def invalid_filter(_request, _exc):
        return JSONResponse({"detail": "Invalid metrics filter"}, status_code=422)

    async def fetch(handler, unavailable):
        if root is None:
            return unavailable("disabled")
        if not permits.acquire(blocking=False):
            return unavailable("unavailable")

        def read():
            try:
                with read_research(root) as db:
                    return unavailable("empty") if db is None else handler(db)
            except (OSError, RuntimeError, ValueError, sqlite3.Error):
                return unavailable("unavailable")
            finally:
                permits.release()

        return await asyncio.shield(asyncio.create_task(asyncio.to_thread(read)))

    @app.get("/v1/metrics", response_model=WeeklyMetrics)
    async def metrics(request: Request, week: Window = Query("latest")):
        if len(request.query_params.multi_items()) > 1 or set(request.query_params) - {"week"}:
            raise HTTPException(status_code=422, detail="Invalid metrics filter")
        return await fetch(lambda db: load_week(db, week),
                           lambda state: WeeklyMetrics(storage=state, window=week))

    @app.get("/v1/benchmarks", response_model=DashboardBenchmarks)
    async def benchmarks(request: Request):
        if request.query_params:
            raise HTTPException(status_code=422, detail="Invalid metrics filter")
        return await fetch(load_benchmarks, lambda state: DashboardBenchmarks(storage=state))

    return app


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket-dir", required=True, type=Path)
    directory = parser.parse_args().socket_dir
    root = os.environ.get("RESEARCH_METRICS_ROOT")
    if (sys.platform != "linux" or not directory.is_absolute() or directory.resolve() != directory
            or not directory.is_dir() or stat.S_IMODE(directory.stat().st_mode) != 0o700
            or directory.stat().st_uid != os.getuid()
            or (root and (directory.is_relative_to(Path(root).resolve()) or Path(root).resolve().is_relative_to(directory)))):
        parser.error("Use an existing separate private Linux socket directory owned by the service.")
    socket_path = directory / "metrics.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(socket_path))
        owned = socket_path.lstat()
        try:
            socket_path.chmod(0o600)
            listener.listen(16)
            capability = object()
            application = dashboard_app(Path(root) if root else None, socket_capability=capability)

            async def private_application(scope, receive, send):
                # Only this launcher installs the non-HTTP capability and binds
                # the wrapper to its owned Unix socket.
                await application({**scope, "docmind.private_metrics": capability}, receive, send)

            server = uvicorn.Server(uvicorn.Config(private_application, proxy_headers=False,
                                                   access_log=False, lifespan="off", limit_concurrency=16))
            signal.signal(signal.SIGTERM, lambda *_: setattr(server, "should_exit", True))
            server.run(sockets=[listener])
        finally:
            try:
                current = socket_path.lstat()
                if (current.st_dev, current.st_ino) == (owned.st_dev, owned.st_ino):
                    socket_path.unlink()
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    main()
