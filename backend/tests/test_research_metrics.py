import asyncio
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.research.contract import ExperimentConfig, ExperimentResult, ExperimentRun, Observation, utc_day
from app.research.schema import APPLICATION_ID, SCHEMA_V1, SCHEMA_VERSION
from app.research.store import (
    AGGREGATE_DAYS, BATCH_SIZE, CLEANUP_BATCH, DATABASE_NAME, EVENT_DAYS, ResearchCapacity,
    ResearchStore, ResearchUnavailable, open_store,
)
from app.research.writer import ResearchWriter

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Research storage is supported on Linux")
DAY = 20_000


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "research"
    path.mkdir(mode=0o700)
    return path


def event(day=DAY, bucket=4):
    return Observation(uuid4(), day, "query.embed_ms", "retrieval", bucket)


def rows(root, sql, parameters=()):
    with closing(sqlite3.connect(root / DATABASE_NAME)) as db:
        return db.execute(sql, parameters).fetchall()


async def until(predicate, seconds=4):
    deadline = monotonic() + seconds
    while not predicate():
        assert monotonic() < deadline, "Research worker did not reach the expected state"
        await asyncio.sleep(0.01)


def test_migration_and_restart_idempotency(root):
    item = event()
    for _ in range(3):
        with open_store(root, clock=lambda: DAY) as store:
            outcome = store.write((item,))
            assert sum(outcome.values()) == 1
    assert outcome == {"duplicate": 1}
    assert rows(root, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
    assert rows(root, "PRAGMA integrity_check") == [("ok",)]
    assert rows(root, "SELECT count FROM operational_daily_cell") == [(1,)]
    assert (root / DATABASE_NAME).stat().st_mode & 0o777 == 0o600


def test_v1_migration_preserves_events_and_aggregates_and_admits_validation_metric(root):
    path = root / DATABASE_NAME
    before = event()
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        path.chmod(0o600)
        for statement in SCHEMA_V1:
            db.execute(statement)
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute("PRAGMA user_version=1")
        db.execute("INSERT INTO research_meta VALUES (1,?)", (DAY,))
        db.execute("INSERT INTO operational_event VALUES (?,?,1,?,?,?)",
                   (before.event_id.bytes, DAY, before.metric, before.cohort, before.bucket))
        db.execute("INSERT INTO operational_daily_cell VALUES (?,1,?,?,?,1)",
                   (DAY, before.metric, before.cohort, before.bucket))
    with open_store(root, clock=lambda: DAY) as store:
        assert store.write((before, replace(event(), metric="query.validation_ms", cohort="generation"))) == {
            "duplicate": 1, "committed": 1,
        }
    with open_store(root, clock=lambda: DAY) as store:
        assert store.write((before,)) == {"duplicate": 1}
    assert rows(root, "SELECT metric,count FROM operational_daily_cell ORDER BY metric") == [
        ("query.embed_ms", 1), ("query.validation_ms", 1),
    ]


def test_rejects_unknown_and_changed_schema_without_overwriting(root):
    with open_store(root):
        pass
    with closing(sqlite3.connect(root / DATABASE_NAME, autocommit=True)) as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(ResearchUnavailable):
        with open_store(root):
            pytest.fail("Unknown schema opened")
    assert rows(root, "PRAGMA user_version") == [(99,)]
    with closing(sqlite3.connect(root / DATABASE_NAME, autocommit=True)) as db:
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        db.execute("CREATE TABLE unexpected (content TEXT)")
    with pytest.raises(ResearchUnavailable):
        with open_store(root):
            pytest.fail("Schema with an unexpected payload table opened")
    assert rows(root, "SELECT name FROM sqlite_schema WHERE name='unexpected'") == [("unexpected",)]


def test_storage_isolation_permissions_symlinks_and_single_owner(root):
    with pytest.raises(ResearchUnavailable):
        with open_store(root, protected=(root / "sessions",)):
            pytest.fail("Overlapping storage opened")
    root.chmod(0o755)
    with pytest.raises(ResearchUnavailable):
        with open_store(root):
            pytest.fail("Nonprivate storage opened")
    root.chmod(0o700)
    with open_store(root):
        with pytest.raises(RuntimeError, match="application owner"):
            with open_store(root):
                pytest.fail("Second owner acquired the database")
    link = root.with_name("link")
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(ResearchUnavailable):
        with open_store(link):
            pytest.fail("Symlink opened")
    target = root / DATABASE_NAME
    os.link(target, root.with_name("linked.sqlite3"))
    with pytest.raises(ResearchUnavailable):
        with open_store(root):
            pytest.fail("Hard-linked SQLite file opened")


def test_allowlist_and_unavailable_versus_measured_zero(root):
    with open_store(root, clock=lambda: DAY) as store:
        for item in (
            {"event_id": str(uuid4()), "query": "private"},
            replace(event(), bucket=True),
            replace(event(), cohort="private filename.pdf"),
            replace(event(), metric="session_token"),
            replace(event(), bucket=99),
            replace(event(), day=True),
            replace(event(), metric="query.prompt_tokens", cohort="unavailable", bucket=0),
        ):
            with pytest.raises(ValueError, match="Invalid research observation"):
                store.write((item,))
        assert store.write((event(bucket=-1), event(bucket=0))) == {"committed": 2}
    assert rows(root, "SELECT bucket,count FROM operational_daily_cell ORDER BY bucket") == [(-1, 1), (0, 1)]
    assert b"private filename" not in (root / DATABASE_NAME).read_bytes()
    with closing(sqlite3.connect(root / DATABASE_NAME, autocommit=True)) as direct:
        with pytest.raises(sqlite3.IntegrityError):
            direct.execute("INSERT INTO operational_event VALUES (?, ?, 1, 'query.embed_ms', 'private', 4)",
                           (uuid4().bytes, DAY))


def test_duplicates_and_conflicting_identifiers(root):
    item = event()
    with open_store(root, clock=lambda: DAY) as store:
        assert store.write((item, item, replace(item, day=DAY - 1), event())) == {
            "committed": 2, "duplicate": 1, "invalid": 1,
        }
    assert rows(root, "SELECT count FROM operational_daily_cell") == [(2,)]


def test_retention_boundaries_and_clock_rollback(root):
    today = DAY
    item = event()
    with open_store(root, clock=lambda: today) as store:
        assert store.write((item, event(day=DAY - 2), event(day=DAY + 1))) == {
            "committed": 1, "sealed_day": 1, "invalid": 1,
        }
        today += EVENT_DAYS - 1
        store.prune()
        assert rows(root, "SELECT count(*) FROM operational_event") == [(1,)]
        today += 1
        store.prune()
        assert rows(root, "SELECT count(*) FROM operational_event") == [(0,)]
        assert rows(root, "SELECT count FROM operational_daily_cell") == [(1,)]
        today = DAY  # Previously sealed days stay closed even if wall time regresses.
        assert store.write((item,)) == {"sealed_day": 1}
        today = DAY + AGGREGATE_DAYS - 1
        store.prune()
        assert rows(root, "SELECT count FROM operational_daily_cell") == [(1,)]
        today += 1
        store.prune()
    assert rows(root, "SELECT count(*) FROM operational_daily_cell") == [(0,)]


async def test_cleanup_batches_and_automatic_cleanup_after_restart(root):
    today = DAY
    with open_store(root, clock=lambda: today) as store:
        assert store.write(tuple(event() for _ in range(CLEANUP_BATCH))) == {"committed": CLEANUP_BATCH}
        store.write((event(), event()))
        today += EVENT_DAYS
        assert store.prune()
        assert rows(root, "SELECT count(*) FROM operational_event") == [(2,)]
    writer = ResearchWriter(root, clock=lambda: today)
    writer.start()
    try:
        await until(lambda: rows(root, "SELECT count(*) FROM operational_event") == [(0,)])
        assert rows(root, "SELECT count FROM operational_daily_cell") == [(CLEANUP_BATCH + 2,)]
    finally:
        assert await writer.wait()


def test_health_snapshot_receipt_is_transactional(root):
    receipt = uuid4()
    with open_store(root, clock=lambda: DAY) as store:
        store.record_health(receipt, {"queue_full": 7})
    with open_store(root, clock=lambda: DAY) as store:
        store.record_health(receipt, {"queue_full": 7})
        store.record_health(uuid4(), {"queue_full": 2})
    assert rows(root, "SELECT reason,count FROM delivery_daily_count") == [("queue_full", 9)]


def test_experiment_validation_indefinite_retention_and_operator_deletion(root):
    config = ExperimentConfig(stack=1, embedding_revision=1, preprocessing_profile=1,
                              execution_profile=1, chunk_size=512, chunk_overlap=64,
                              distance="squared_l2", normalized=True, top_k=4,
                              retrieval_profile=1, context_tokens=4096, output_reserve=1024)
    run = ExperimentRun(dataset_revision=1, labels_revision=1, protocol_revision=1, scorer_revision=1,
                        fixture_kind="synthetic", code_revision=b"a" * 32, manifest_digest=b"b" * 32,
                        result_digest=b"c" * 32, utc_minute=DAY * 1440, seed=42, repetition=0, outcome="complete")
    result = ExperimentResult(metric="precision_at_k", split=1, k=4, stratum=0,
                              value=0.5, denominator=12, coverage=1.0, method="deterministic")
    with pytest.raises(ValidationError):
        ExperimentRun(**run.model_dump(), filename="visitor.pdf")
    with pytest.raises(ValidationError):
        ExperimentRun.model_validate({**run.model_dump(), "fixture_kind": "visitor"})
    with open_store(root, clock=lambda: DAY) as store:
        with pytest.raises(sqlite3.IntegrityError):
            store.save_experiment(config, run, (result, result))
        assert rows(root, "SELECT count(*) FROM experiment_run") == [(0,)]
        assert rows(root, "SELECT count(*) FROM experiment_config") == [(0,)]
        identifier = store.save_experiment(config, run, (result,))
    with open_store(root, clock=lambda: DAY + 100 * 365) as store:
        store.prune()
        assert rows(root, "SELECT value FROM experiment_result") == [(0.5,)]
        assert store.delete_experiment(identifier)
        assert not store.delete_experiment(identifier)
    assert rows(root, "SELECT count(*) FROM experiment_result") == [(0,)]
    assert rows(root, "SELECT count(*) FROM experiment_config") == [(0,)]


async def test_parallel_producers_and_shutdown_drain(root):
    writer = ResearchWriter(root, clock=lambda: DAY)
    writer.start()
    shared = event()

    def submit(_):
        return writer.offer(shared) and writer.offer(event())

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            assert all(executor.map(submit, range(160)))
    finally:
        assert await writer.wait()
    assert writer.counts()["committed"] == 161
    assert writer.counts()["duplicate"] == 159
    assert rows(root, "SELECT count FROM operational_daily_cell") == [(161,)]
    assert rows(root, "SELECT count FROM delivery_daily_count WHERE reason='duplicate'") == [(159,)]
    assert not writer.offer(event())
    assert writer.counts()["shutdown"] == 1


async def test_queue_overflow_and_prohibited_fields_are_accounted(root):
    writer = ResearchWriter(root, clock=lambda: DAY, queue_size=2)
    assert writer.offer(event()) and writer.offer(event())
    assert not writer.offer(event())
    assert not writer.offer({"ip": "private"})
    writer.start()
    assert await writer.wait()
    assert writer.counts() == {"offered": 4, "accepted": 2, "queue_full": 1, "invalid": 1, "committed": 2}
    assert rows(root, "SELECT count FROM delivery_daily_count WHERE reason='queue_full'") == [(1,)]


async def test_lock_contention_recovers_without_duplicate(root):
    with open_store(root, clock=lambda: DAY):
        pass
    writer = ResearchWriter(root, clock=lambda: DAY, busy_timeout_ms=10)
    with closing(sqlite3.connect(root / DATABASE_NAME, autocommit=True)) as locker:
        locker.execute("BEGIN IMMEDIATE")
        writer.start()
        item = event()
        assert writer.offer(item)
        try:
            await until(lambda: writer.counts().get("retry", 0) > 0)
        finally:
            locker.execute("ROLLBACK")
    try:
        assert writer.offer(item)
    finally:
        assert await writer.wait()
    assert rows(root, "SELECT count FROM operational_daily_cell") == [(1,)]
    assert writer.counts()["duplicate"] == 1


async def test_commit_acknowledgement_loss_retries_the_same_observations(root, monkeypatch):
    original = ResearchStore.write
    attempts = []

    def lose_first_ack(store, observations):
        attempts.append(observations)
        result = original(store, observations)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("synthetic acknowledgement loss")
        return result

    monkeypatch.setattr(ResearchStore, "write", lose_first_ack)
    writer = ResearchWriter(root, clock=lambda: DAY)
    writer.start()
    try:
        assert writer.offer(event())
        await until(lambda: writer.counts().get("duplicate") == 1)
    finally:
        assert await writer.wait()
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert rows(root, "SELECT count FROM operational_daily_cell") == [(1,)]


async def test_unavailable_storage_drops_bounded_and_recovers(root, caplog):
    missing = root / "dedicated-private-path"
    writer = ResearchWriter(missing, clock=lambda: DAY)
    writer.start()
    assert writer.offer(event())
    try:
        await until(lambda: writer.counts().get("writer_unavailable") == 1)
        missing.mkdir(mode=0o700)
        assert writer.offer(event())
        await until(lambda: writer.counts().get("committed") == 1)
    finally:
        assert await writer.wait()
    assert rows(missing, "SELECT count FROM delivery_daily_count WHERE reason='writer_unavailable'") == [(1,)]
    assert str(missing) not in caplog.text


def test_main_page_cap_rolls_back_batch(root):
    limit = 160 * 1024
    committed = 0
    with open_store(root, clock=lambda: DAY, max_database_bytes=limit) as store:
        for _ in range(100):
            try:
                store.write(tuple(event() for _ in range(BATCH_SIZE)))
            except sqlite3.OperationalError as error:
                assert error.sqlite_errorcode == sqlite3.SQLITE_FULL
                break
            committed += BATCH_SIZE
        else:
            pytest.fail("SQLite never enforced the page limit")
    assert committed > 0
    assert rows(root, "SELECT count(*) FROM operational_event") == [(committed,)]
    assert rows(root, "SELECT count FROM operational_daily_cell") == [(committed,)]
    assert (root / DATABASE_NAME).stat().st_size <= limit


async def test_disk_headroom_drops_only_metrics_and_reports_loss(root):
    with open_store(root, clock=lambda: DAY):
        pass
    writer = ResearchWriter(root, clock=lambda: DAY, minimum_free_bytes=2**63 - 1)
    writer.start()
    assert writer.offer(event())
    try:
        await until(lambda: writer.counts().get("capacity") == 1)
    finally:
        assert await writer.wait()
    assert rows(root, "SELECT count(*) FROM operational_event") == [(0,)]
    assert rows(root, "SELECT count FROM delivery_daily_count WHERE reason='capacity'") == [(1,)]


def test_abrupt_process_recovers_hot_journal(root):
    with open_store(root, clock=lambda: DAY) as store:
        store.write((event(),))
    script = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], autocommit=True)
db.execute("PRAGMA cache_size=1")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE operational_daily_cell SET count=7")
db.executemany("INSERT INTO delivery_daily_count VALUES (?, 'offered', 99)", ((i,) for i in range(3000)))
os._exit(67)
"""
    process = subprocess.run([sys.executable, "-c", script, str(root / DATABASE_NAME)], timeout=10)
    assert process.returncode == 67
    assert (root / (DATABASE_NAME + "-journal")).is_file()
    with open_store(root, clock=lambda: DAY) as store:
        assert store.write((event(),)) == {"committed": 1}
    assert rows(root, "SELECT count FROM operational_daily_cell") == [(2,)]
    assert rows(root, "SELECT count(*) FROM delivery_daily_count") == [(0,)]
    assert rows(root, "PRAGMA integrity_check") == [("ok",)]


async def test_session_expiry_is_independent(root, tmp_path):
    from app.sessions.repository import SessionRepository
    from app.sessions.service import AnonymousSessionService

    now = datetime(2026, 1, 1, tzinfo=UTC)
    repository = SessionRepository(tmp_path / "session" / "sessions.sqlite3")
    service = AnonymousSessionService(repository, clock=lambda: now)
    await repository.initialize()
    try:
        created = await service.create()
        with open_store(root, protected=(repository.path.parent,), clock=lambda: DAY) as store:
            store.write((event(),))
        now += timedelta(hours=1, seconds=1)
        assert await service.lookup_active(created.credential) is None
        assert rows(root, "SELECT count FROM operational_daily_cell") == [(1,)]
        assert created.credential.encode() not in (root / DATABASE_NAME).read_bytes()
    finally:
        await repository.close()


@pytest.mark.parametrize("mode", ["off", "unsafe", "on"])
async def test_lifespan_persistence_is_optional_and_isolated(root, monkeypatch, mode):
    import app.main as main

    async def no_op():
        pass

    monkeypatch.setattr(main, "init_database", no_op)
    monkeypatch.setattr(main, "close_database", no_op)
    monkeypatch.setattr(main, "warm_prompt_templates", lambda: None)
    monkeypatch.setattr(main, "_warm_embeddings", lambda _: no_op())
    selected = root if mode == "on" else (root / "missing" if mode == "unsafe" else None)
    monkeypatch.setattr(main._settings, "research_metrics_root", str(selected) if selected else None)
    app = main.create_application()
    async with main.lifespan(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/health")).status_code == 200
        writer = app.state.research_metrics
        if mode == "on":
            assert writer.offer(event(day=utc_day()))
        elif mode == "off":
            assert writer is None
    if mode == "on":
        assert rows(root, "SELECT count FROM operational_daily_cell") == [(1,)]
    else:
        assert list(root.iterdir()) == []
