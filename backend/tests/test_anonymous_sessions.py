"""Deterministic lifecycle and real SQLite transactions; no account migration."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Event, Lock

from fastapi.testclient import TestClient
import pytest

from app.sessions.models import CleanupState, SessionStatus
from app.sessions.repository import SessionCollision, SessionRepository, SessionStoreUnavailable
from app.sessions.service import AnonymousSessionService, credential_digest


class Clock:
    def __init__(self):
        self.now = datetime(2030, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def store(tmp_path, event_loop):
    clock = Clock()
    repo = SessionRepository(tmp_path / "private" / "sessions.sqlite3")
    event_loop.run_until_complete(repo.initialize())
    service = AnonymousSessionService(repo, clock=clock)
    yield service, repo, clock
    event_loop.run_until_complete(repo.close())


async def test_creation_entropy_owner_and_digest_only_persistence(store, monkeypatch):
    service, repo, clock = store
    calls = []
    generator = secrets.token_urlsafe
    def generate(n):
        calls.append(n)
        return generator(n)
    monkeypatch.setattr(secrets, "token_urlsafe", generate)
    created = [await service.create() for _ in range(20)]
    assert calls == [32] * 20  # Contract uses OS-backed secrets, not a statistical RNG proof.
    assert len({s.credential for s in created}) == len({s.session.owner_id for s in created}) == 20
    for s in created:
        assert len(base64.urlsafe_b64decode(s.credential + "=")) == 32
        assert s.session.owner_id.startswith("anon_") and s.session.owner_id != s.credential
        assert s.session.created_at == clock.now == s.session.last_activity_at
        assert s.session.expires_at == clock.now + timedelta(seconds=3600)
        assert s.session.status == SessionStatus.ACTIVE and s.session.cleanup_state == CleanupState.NOT_READY
        assert s.credential not in repr(s)
        assert s.session.credential_digest == hashlib.sha256(b"DocMind anonymous session v1\0" + s.credential.encode()).digest()
    with sqlite3.connect(repo.path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        names = {r[1] for r in db.execute("PRAGMA table_info(anonymous_sessions)")}
        assert names == {"owner_id", "credential_digest", "created_at", "last_activity_at", "expires_at", "expired_at", "revoked_at", "cleanup_state", "cleanup_eligible_at"}
        dump = "\n".join(db.iterdump())
        for s in created:
            assert s.credential not in dump
        assert db.execute("SELECT COUNT(DISTINCT credential_digest) FROM anonymous_sessions").fetchone()[0] == 20
    for file in repo.path.parent.iterdir():
        for s in created:
            assert s.credential.encode() not in file.read_bytes()
    if os.name != "nt":
        assert repo.path.stat().st_mode & 0o077 == repo.path.parent.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("credential", [None, "", "invalid", "' OR 1=1 --", "x" * 10000, "=" * 43, "_" * 43])
async def test_invalid_credentials_never_create_or_renew(store, credential):
    service, repo, _ = store
    await service.create()
    assert await service.lookup_active(credential) is None
    assert await service.renew_for_activity(credential) is None
    assert await service.revoke(credential) is None
    with sqlite3.connect(repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 1


async def test_lookup_is_passive_and_cannot_cross_sessions(store):
    service, _, clock = store
    a, b = await service.create(), await service.create()
    clock.advance(3599)
    assert await service.lookup_active(a.credential) == a.session
    assert (await service.lookup_active(b.credential)).owner_id == b.session.owner_id
    assert a.session.owner_id != b.session.owner_id
    assert await service.lookup_active(secrets.token_urlsafe(32)) is None


@pytest.mark.parametrize("offset,active", [(3599.999999, True), (3600, False), (3600.000001, False)])
async def test_exact_expiration_boundary_and_irreversible_expiration(store, offset, active):
    service, repo, clock = store
    s = await service.create()
    clock.advance(offset)
    assert (await service.lookup_active(s.credential) is not None) == active
    if not active:
        record = await repo.lookup(s.session.credential_digest, clock)
        assert record.status == SessionStatus.EXPIRED and record.cleanup_eligible_at == s.session.expires_at
        clock.advance(-4000)  # Once observed expired, wall-clock rollback cannot revive it.
        assert await service.renew_for_activity(s.credential) is None
        assert await service.lookup_active(s.credential) is None


async def test_configurable_meaningful_activity_and_monotonic_renewal(store):
    _, repo, clock = store
    service = AnonymousSessionService(repo, inactivity_seconds=10, clock=clock)
    s = await service.create()
    clock.advance(9)
    renewed = await service.renew_for_activity(s.credential)
    assert renewed.last_activity_at == clock.now
    assert renewed.expires_at == s.session.created_at + timedelta(seconds=19)
    clock.advance(-5)
    assert (await service.renew_for_activity(s.credential)).expires_at == renewed.expires_at
    assert (await service.lookup_active(s.credential)).last_activity_at == renewed.last_activity_at
    clock.now = renewed.expires_at
    assert await service.renew_for_activity(s.credential) is None


async def test_revocation_is_idempotent_and_terminal(store):
    service, _, clock = store
    s = await service.create()
    revoked = await service.revoke(s.credential)
    assert revoked.status == SessionStatus.REVOKED and revoked.cleanup_state == CleanupState.PENDING
    clock.advance(10)
    assert (await service.revoke(s.credential)).revoked_at == revoked.revoked_at
    assert await service.lookup_active(s.credential) is None
    assert await service.renew_for_activity(s.credential) is None


async def test_concurrent_renewals_across_repository_instances(store):
    service, repo, clock = store
    s = await service.create()
    other = SessionRepository(repo.path)
    await other.initialize()
    counter, lock = 0, Lock()
    def advancing_clock():
        nonlocal counter
        with lock:
            counter += 1
            return clock.now + timedelta(seconds=counter)
    a = AnonymousSessionService(repo, clock=advancing_clock)
    b = AnonymousSessionService(other, clock=advancing_clock)
    try:
        results = await asyncio.gather(*[(a if i % 2 else b).renew_for_activity(s.credential) for i in range(40)])
        assert all(results)
        record = await repo.lookup(s.session.credential_digest, clock)
        assert record.last_activity_at == clock.now + timedelta(seconds=40)
        assert record.expires_at == clock.now + timedelta(seconds=3640)
    finally:
        await other.close()


async def test_concurrent_revocation_and_renewal_is_terminal(store):
    service, repo, clock = store
    s = await service.create()
    other = SessionRepository(repo.path)
    await other.initialize()
    b = AnonymousSessionService(other, clock=clock)
    try:
        await asyncio.gather(service.renew_for_activity(s.credential), b.revoke(s.credential))
        assert await service.lookup_active(s.credential) is None
        assert await b.renew_for_activity(s.credential) is None
        assert (await repo.lookup(s.session.credential_digest, clock)).status == SessionStatus.REVOKED
    finally:
        await other.close()


async def test_clock_sampled_after_external_lock_expiration(store, monkeypatch):
    service, repo, clock = store
    s = await service.create()
    lock = sqlite3.connect(repo.path, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    entered = Event()
    original = repo._connect
    def connect():
        connection = original()
        entered.set()
        return connection
    monkeypatch.setattr(repo, "_connect", connect)
    task = asyncio.create_task(service.renew_for_activity(s.credential))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        clock.advance(3600)
        lock.rollback()
        assert await asyncio.wait_for(task, 2) is None
    finally:
        lock.close()
        await asyncio.gather(task, return_exceptions=True)


async def test_collision_retries_never_overwrite_and_are_bounded(store, monkeypatch):
    service, repo, _ = store
    first = await service.create()
    calls = []
    def collide(n):
        calls.append(n)
        return first.credential
    monkeypatch.setattr(secrets, "token_urlsafe", collide)
    with pytest.raises(SessionCollision):
        await service.create()
    assert calls == [32, 32, 32]
    assert await service.lookup_active(first.credential) == first.session
    with sqlite3.connect(repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 1


async def test_creation_recovers_from_a_single_collision(store, monkeypatch):
    service, _, _ = store
    first = await service.create()
    fresh = secrets.token_urlsafe(32)
    credentials = iter([first.credential, fresh])
    monkeypatch.setattr(secrets, "token_urlsafe", lambda n: next(credentials))
    second = await service.create()
    assert second.credential == fresh and second.session.owner_id != first.session.owner_id
    assert await service.lookup_active(first.credential) == first.session


async def test_owner_collision_is_rejected_without_overwrite(store):
    service, repo, clock = store
    s = await service.create()
    with pytest.raises(SessionCollision):
        await repo.create(s.session.owner_id, credential_digest(secrets.token_urlsafe(32)), clock, 3600)
    assert await service.lookup_active(s.credential) == s.session


async def test_restart_preserves_state_and_raw_credential_absence(store):
    service, repo, clock = store
    s = await service.create()
    await repo.close()
    await repo.initialize()
    assert await service.lookup_active(s.credential) == s.session
    assert s.credential.encode() not in repo.path.read_bytes()


async def test_cleanup_eligibility_retains_owner_metadata(store):
    service, repo, clock = store
    expired, revoked, active = [await service.create() for _ in range(3)]
    await service.revoke(revoked.credential)
    clock.advance(3590)
    await service.renew_for_activity(active.credential)
    clock.advance(10)
    assert {s.owner_id for s in await service.expired_sessions()} == {expired.session.owner_id}
    candidates = await service.cleanup_candidates()
    assert {s.owner_id for s in candidates} == {expired.session.owner_id, revoked.session.owner_id}
    assert all(s.cleanup_state == CleanupState.PENDING for s in candidates)
    assert len(await service.cleanup_candidates(limit=1)) == 1
    with sqlite3.connect(repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 3


async def test_busy_is_bounded_fails_closed_without_blocking_event_loop(store):
    service, repo, _ = store
    repo.busy_timeout_ms = 25
    s = await service.create()
    lock = sqlite3.connect(repo.path, isolation_level=None)
    lock.execute("BEGIN IMMEDIATE")
    try:
        task = asyncio.create_task(service.lookup_active(s.credential))
        # Event-loop scheduling proceeds while SQLite waits in its worker thread.
        await asyncio.wait_for(asyncio.to_thread(lambda: True), 1)
        with pytest.raises(SessionStoreUnavailable):
            await asyncio.wait_for(task, 2)
    finally:
        lock.rollback()
        lock.close()
    assert await service.lookup_active(s.credential) == s.session


async def test_transaction_rollback_preserves_state(store):
    service, repo, _ = store
    s = await service.create()
    def fail_after_update(db):
        db.execute("DELETE FROM anonymous_sessions WHERE owner_id=?", (s.session.owner_id,))
        raise RuntimeError("Synthetic transaction failure")
    with pytest.raises(RuntimeError):
        await repo._transaction(fail_after_update)
    assert await service.lookup_active(s.credential) == s.session


async def test_invalid_clock_rolls_back_without_creating_a_session(store):
    service, repo, _ = store
    service.clock = lambda: datetime(2030, 1, 1)  # Persisted deadlines require UTC-aware input.
    with pytest.raises(ValueError, match="timezone-aware"):
        await service.create()
    with sqlite3.connect(repo.path) as db:
        assert db.execute("SELECT COUNT(*) FROM anonymous_sessions").fetchone()[0] == 0


async def test_missing_table_failure_is_safe_and_never_authorizes(store, caplog):
    service, repo, _ = store
    s = await service.create()
    with sqlite3.connect(repo.path) as db:
        db.execute("DROP TABLE anonymous_sessions")
    for operation in [service.lookup_active, service.renew_for_activity, service.revoke]:
        with pytest.raises(SessionStoreUnavailable) as exc:
            await operation(s.credential)
        assert s.credential not in str(exc.value) and str(repo.path) not in str(exc.value)
    assert s.credential not in caplog.text
    assert s.credential not in repr(s)


async def test_close_waits_for_cancelled_worker_and_rejects_future_calls(store):
    service, repo, _ = store
    entered, release = Event(), Event()
    def held(db):
        entered.set()
        assert release.wait(2)
    task = asyncio.create_task(repo._transaction(held))
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    close = asyncio.create_task(repo.close())
    try:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(close, 2)
        assert repo._anchor is None
        with pytest.raises(SessionStoreUnavailable):
            await service.create()
    finally:
        release.set()


@pytest.mark.parametrize("kind", ["corrupt", "future_schema", "directory"])
async def test_initialization_fails_closed(tmp_path, kind):
    parent = tmp_path / "private"
    parent.mkdir(mode=0o700)
    path = parent / "sessions.sqlite3"
    if kind == "corrupt":
        path.write_bytes(b"synthetic invalid sqlite")
        path.chmod(0o600)
    elif kind == "directory":
        path.mkdir()
    else:
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA user_version=99")
        path.chmod(0o600)
    repo = SessionRepository(path)
    with pytest.raises(SessionStoreUnavailable):
        await repo.initialize()
    with pytest.raises(SessionStoreUnavailable):
        await repo.lookup(b"x" * 32, Clock())


@pytest.mark.parametrize("timeout", [0, -1, 31_536_001])
def test_timeout_configuration_rejects_invalid_values(timeout):
    from app.config import Settings
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Settings(anonymous_session_inactivity_seconds=timeout)


def test_default_configuration_and_storage_outside_source(tmp_path):
    from app.config import Settings
    from pydantic import ValidationError
    settings = Settings()
    assert settings.anonymous_session_inactivity_seconds == 3600
    assert settings.anonymous_session_busy_timeout_ms == 250
    assert Path(settings.anonymous_session_db_path).is_absolute()
    for path in ["relative.sqlite3", str(Path(__file__).resolve().parent / "sessions.sqlite3"), str(tmp_path / "OneDrive" / "sessions.sqlite3")]:
        with pytest.raises(ValidationError):
            Settings(anonymous_session_db_path=path)


@pytest.mark.parametrize("failure", [None, "sessions", "chroma"])
def test_application_lifecycle_and_preserved_account_protection(tmp_path, monkeypatch, failure):
    from app import main
    path = tmp_path / "private" / "sessions.sqlite3"
    monkeypatch.setattr(main._settings, "anonymous_session_db_path", str(path))
    calls = []
    async def init():
        calls.append("chroma_init")
        if failure == "chroma":
            raise OSError("synthetic startup failure")
    async def close():
        calls.append("chroma_close")
    async def warm(app):
        pass
    monkeypatch.setattr(main, "init_database", init)
    monkeypatch.setattr(main, "close_database", close)
    monkeypatch.setattr(main, "_warm_embeddings", warm)
    monkeypatch.setattr(main, "warm_prompt_templates", lambda: None)
    if failure == "sessions":
        async def unavailable(repo):
            raise SessionStoreUnavailable()
        monkeypatch.setattr(SessionRepository, "initialize", unavailable)
    app = main.create_application()
    if failure:
        with pytest.raises((SessionStoreUnavailable, RuntimeError)):
            with TestClient(app):
                pytest.fail("Unusable storage must prevent startup")
    else:
        with TestClient(app) as http:
            service = app.state.anonymous_sessions
            created = http.portal.call(service.create)
            assert http.portal.call(service.lookup_active, created.credential)
            paths = http.get("/openapi.json").json()["paths"]
            assert len(paths) == 5
            assert set(paths["/api/v1/session"]) == {"get", "post", "delete"}
            assert set(paths["/api/v1/session/activity"]) == {"post"}
            assert http.get("/api/v1/documents/").status_code == 404
    # Failing before Chroma initialization must not close a client this lifespan never acquired.
    assert calls == ([] if failure == "sessions" else ["chroma_init", "chroma_close"])
    assert not app.state.anonymous_session_repository._open
