"""R1.4 synthetic lifecycle contracts; no anonymous production resource integration."""

import asyncio
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event
from time import perf_counter
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.config import get_settings
from app.ownership import OwnerType, _issue_owner
from app.sessions.authorization import SessionAuthorizer
from app.sessions.journal import CleanupJournal, FailureCategory
from app.sessions.lifecycle import CleanupTarget, ResourceStore, SessionLifecycle
from app.sessions.operations import OperationCoordinator
from app.sessions.repository import SCHEMA, SessionRepository, SessionStoreUnavailable, timestamp
from app.sessions.service import AnonymousSessionService
from test_anonymous_sessions import Clock, store


@pytest.fixture
def foundation(store):
    service,repo,clock=store
    auth=SessionAuthorizer(service,get_settings())
    ops=OperationCoordinator(auth)
    service.on_terminal=ops.terminate
    manager=SessionLifecycle(service,ops,drain_seconds=.02,handler_seconds=.02,retry_seconds=1,retry_max_seconds=4)
    return SimpleNamespace(service=service,repo=repo,clock=clock,auth=auth,ops=ops,manager=manager,journal=manager.journal)


async def owner(f):
    created=await f.service.create()
    return created,_issue_owner(OwnerType.SESSION,created.session.owner_id,created.session.expires_at)


def rows(f):
    with sqlite3.connect(f.repo.path) as db:
        db.row_factory=sqlite3.Row
        return [dict(row) for row in db.execute('SELECT * FROM session_cleanup_jobs ORDER BY owner_id')]


class SyntheticHandler:
    def __init__(self,store,resources,events):
        self.store=store
        self.resources=resources
        self.events=events
        self.failure=None

    async def cleanup(self,target):
        assert type(target) is CleanupTarget and target.owner_type==OwnerType.SESSION
        self.events.append((self.store.value,'cleanup'))
        if self.failure=='cleanup':
            raise RuntimeError('private synthetic resource contents must never reach diagnostics')
        self.resources.discard(target.owner_id)

    async def verify_absent(self,target):
        self.events.append((self.store.value,'verify'))
        if self.failure=='verify_raise':
            raise RuntimeError('sensitive synthetic provider payload')
        return self.failure!='verify' and target.owner_id not in self.resources


def configure(f,*handlers,**kwargs):
    f.manager=SessionLifecycle(f.service,f.ops,handlers=handlers,required_stores={h.store for h in handlers},
        drain_seconds=.02,handler_seconds=.02,retry_seconds=1,retry_max_seconds=4,**kwargs)
    return f.manager


async def test_default_configuration_and_startup_reconciliation(foundation):
    f=foundation
    assert get_settings().anonymous_session_inactivity_seconds==3600
    assert get_settings().anonymous_session_sweep_seconds==60
    created,_=await owner(f)
    f.clock.advance(3600)
    await f.manager.start()
    try:
        assert rows(f)[0]['state']=='complete' and rows(f)[0]['outcome']=='no_stores'
        assert await f.service.lookup_active(created.credential) is None
    finally:
        await f.manager.stop()


async def test_sweep_wait_is_configurable_without_busy_poll(foundation):
    f=foundation
    waiting=asyncio.Event()
    observed=[]
    async def wait(seconds):
        observed.append(seconds);waiting.set();await asyncio.Event().wait()
    configure(f,sweep_seconds=17,wait=wait)
    await f.manager.start()
    await asyncio.wait_for(waiting.wait(),1)
    assert observed==[17] and f.manager.diagnostics()['sweeps']==1
    await f.manager.stop()


async def test_expiration_discovery_is_bounded_and_deadline_denial_immediate(foundation):
    f=foundation
    created=[(await owner(f))[0] for _ in range(7)]
    f.clock.advance(3600)
    f.manager.batch_size=2
    await f.manager.sweep()
    assert len(rows(f))==2
    # A not-yet-swept session is denied immediately by ordinary authorization.
    remaining=[item for item in created if item.session.owner_id not in {row['owner_id'] for row in rows(f)}]
    assert await f.service.lookup_active(remaining[0].credential) is None
    assert len(rows(f))==3


async def test_overlapping_sweep_is_skipped_with_synchronization_barrier(foundation,monkeypatch):
    f=foundation
    entered,release=asyncio.Event(),asyncio.Event()
    original=f.service.expired_sessions
    async def held(**kwargs):
        entered.set();await release.wait();return await original(**kwargs)
    monkeypatch.setattr(f.service,'expired_sessions',held)
    task=asyncio.create_task(f.manager.sweep())
    await entered.wait()
    try:
        assert await f.manager.sweep() is False
        assert f.manager.diagnostics()['overlap_skipped']==1
    finally:
        release.set();await task


@pytest.mark.parametrize('terminal',['expire','revoke'])
async def test_terminal_transition_schedules_exactly_one_durable_job(foundation,terminal):
    f=foundation;created,context=await owner(f)
    if terminal=='expire':
        f.clock.advance(3600)
        assert await f.service.lookup_active(created.credential) is None
    else:
        await f.service.revoke(created.credential)
    await f.service.revoke(created.credential)
    assert await f.service.renew_for_activity(created.credential) is None
    job=rows(f)[0]
    assert len(rows(f))==1 and job['state']=='pending' and job['attempts']==0
    assert created.credential not in json.dumps(job) and 'credential_digest' not in job
    with sqlite3.connect(f.repo.path) as db:
        assert db.execute('SELECT cleanup_eligible_at FROM anonymous_sessions').fetchone()[0]==job['eligible_at']


async def test_terminal_transition_and_journal_insert_rollback_together(foundation):
    f=foundation;created,_=await owner(f)
    with sqlite3.connect(f.repo.path) as db:
        db.execute("CREATE TRIGGER injected_failure BEFORE INSERT ON session_cleanup_jobs BEGIN SELECT RAISE(ABORT,'private failure'); END")
    with pytest.raises(SessionStoreUnavailable):
        await f.service.revoke(created.credential)
    assert not rows(f)
    assert await f.service.lookup_active(created.credential) is not None


async def test_v1_migration_backfills_terminal_obligation_without_changing_session_columns(tmp_path):
    path=tmp_path/'private'/'legacy.sqlite3';path.parent.mkdir(mode=0o700)
    with sqlite3.connect(path) as db:
        db.execute(SCHEMA)
        db.execute('PRAGMA user_version=1')
        db.execute("INSERT INTO anonymous_sessions VALUES(?,?,0,0,1,1,NULL,'pending',1)",('anon_'+'a'*32,b'0'*32))
    os.chmod(path,0o600)
    repo=SessionRepository(path)
    await repo.initialize()
    try:
        with sqlite3.connect(path) as db:
            assert db.execute('PRAGMA user_version').fetchone()[0]==5
            assert db.execute('SELECT state,attempts FROM session_cleanup_jobs').fetchone()==('pending',0)
            assert len(db.execute('PRAGMA table_info(anonymous_sessions)').fetchall())==9
    finally:await repo.close()


async def test_concurrent_claims_are_atomic_across_repository_instances(foundation):
    f=foundation;created,_=await owner(f);await f.service.revoke(created.credential)
    other=SessionRepository(f.repo.path);await other.initialize()
    try:
        claims=await asyncio.gather(f.journal.claim(),CleanupJournal(other,f.clock).claim())
        assert sum(claim is not None for claim in claims)==1
        assert rows(f)[0]['attempts']==1
    finally:await other.close()


async def test_live_lease_is_not_stolen_and_expired_claim_is_fenced(foundation):
    f=foundation;created,_=await owner(f);await f.service.revoke(created.credential)
    claim=await f.journal.claim(lease_seconds=2)
    assert await f.journal.recover(retry_seconds=1)==0
    assert await f.journal.claim() is None
    f.clock.advance(2)
    assert await f.journal.complete(claim,no_stores=True) is False
    assert await f.journal.recover(retry_seconds=1)==1
    assert rows(f)[0]['failure']=='interrupted'
    assert await f.journal.claim() is None
    f.clock.advance(1)
    replacement=await f.journal.claim()
    assert replacement.token!=claim.token and replacement.attempts==2
    assert await f.journal.complete(claim,no_stores=True) is False
    assert await f.journal.complete(replacement,no_stores=True)


async def test_completed_cleanup_is_idempotent_and_revocation_cannot_requeue_it(foundation):
    f=foundation;created,_=await owner(f);await f.service.revoke(created.credential)
    await f.manager.sweep()
    before=rows(f)
    for _ in range(3):
        await f.service.revoke(created.credential);await f.manager.sweep()
    assert rows(f)==before
    assert (await f.repo.lookup_owner(created.session.owner_id,f.clock)).cleanup_state.value=='complete'
    assert await f.service.lookup_active(created.credential) is None


async def test_cross_owner_claim_substitution_cannot_complete_or_retry(foundation):
    f=foundation;a,_=await owner(f);b,_=await owner(f)
    await f.service.revoke(a.credential);await f.service.revoke(b.credential)
    claim=await f.journal.claim()
    other=b.session.owner_id if claim.owner_id==a.session.owner_id else a.session.owner_id
    forged=replace(claim,owner_id=other)
    assert not await f.journal.current(forged)
    assert not await f.journal.complete(forged)
    assert not await f.journal.retry(forged,FailureCategory.HANDLER)
    assert await f.journal.current(claim)
    with pytest.raises(TypeError):CleanupTarget(owner_id=other)


@pytest.mark.parametrize('terminal',['expire','revoke'])
async def test_terminal_registration_rejected(foundation,terminal):
    f=foundation;created,context=await owner(f)
    if terminal=='expire':f.clock.advance(3600)
    else:await f.service.revoke(created.credential)
    with pytest.raises(HTTPException) as error:
        async with f.ops.register(context):pytest.fail('terminal operation registered')
    assert error.value.status_code==401 and f.ops.active_count==0


@pytest.mark.parametrize("boundary", ["before_lookup", "after_snapshot"])
async def test_registration_revocation_race_is_closed_before_protected_work(foundation, monkeypatch, boundary):
    f = foundation
    created, context = await owner(f)
    entered, release = asyncio.Event(), asyncio.Event()
    original = f.auth.revalidate

    async def pause():
        entered.set()
        await release.wait()

    async def held(owner):
        if boundary == "before_lookup":
            await pause()
        current = await original(owner)
        if boundary == "after_snapshot":
            await pause()
        return current

    monkeypatch.setattr(f.auth, "revalidate", held)

    async def register():
        with pytest.raises(HTTPException) as denied:
            async with f.ops.register(context):
                pytest.fail("Revocation race admitted work")
        assert denied.value.status_code == 401

    task = asyncio.create_task(register())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert f.ops.active_count == 1
        await f.service.revoke(created.credential)
        release.set()
        await asyncio.wait_for(task, 3)
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert f.ops.active_count == 0


@pytest.mark.parametrize('exit_mode',['success','failure','cancellation'])
async def test_registry_cleanup_after_all_operation_exits(foundation,exit_mode):
    f=foundation;_,context=await owner(f)
    entered,release=asyncio.Event(),asyncio.Event()
    async def work():
        async with f.ops.register(context) as operation:
            assert await operation.checkpoint()
            entered.set();await release.wait()
            if exit_mode=='failure':raise RuntimeError('synthetic failure')
    task=asyncio.create_task(work());await entered.wait()
    assert f.ops.active_count==1
    if exit_mode=='cancellation':task.cancel()
    else:release.set()
    result=await asyncio.gather(task,return_exceptions=True)
    assert f.ops.active_count==0
    if exit_mode=='failure':assert isinstance(result[0],RuntimeError)
    if exit_mode=='cancellation':assert isinstance(result[0],asyncio.CancelledError)


@pytest.mark.parametrize('terminal',['expire','revoke'])
async def test_registered_operations_receive_termination_signal(foundation,terminal):
    f=foundation;created,context=await owner(f)
    async with f.ops.register(context) as operation:
        if terminal=='expire':
            f.clock.advance(3600);await f.ops.poll()
        else:await f.service.revoke(created.credential)
        assert operation.cancelled.is_set()
        with pytest.raises(HTTPException):await operation.checkpoint()


async def test_operation_capacity_bounded_and_account_context_rejected(foundation):
    f=foundation;_,a=await owner(f);_,b=await owner(f);_,c=await owner(f)
    f.ops.max_operations=2;f.ops.max_per_owner=1
    async with f.ops.register(a),f.ops.register(b):
        for context in (a,c):
            with pytest.raises(HTTPException) as error:
                async with f.ops.register(context):pytest.fail('capacity bypass')
            assert error.value.status_code==503
    account=_issue_owner(OwnerType.ACCOUNT,a.owner_id,a.authorized_until)
    with pytest.raises(HTTPException):
        async with f.ops.register(account):pytest.fail('account operation accepted')


async def test_cleanup_waits_for_writers_and_uncooperative_work_cannot_report_complete(foundation):
    f=foundation;created,context=await owner(f)
    events=[];resources={context.owner_id}
    configure(f,SyntheticHandler(ResourceStore.PDF,resources,events))
    async with f.ops.register(context) as operation:
        await f.service.revoke(created.credential)
        start=perf_counter();await f.manager.sweep()
        assert perf_counter()-start<1
        assert operation.cancelled.is_set() and not events
        assert rows(f)[0]['state']=='retry' and rows(f)[0]['failure']=='writers_active'
        assert context.owner_id in resources
    f.clock.advance(1);await f.manager.sweep()
    assert rows(f)[0]['state']=='complete' and not resources


async def test_cooperative_operation_drains_before_handlers(foundation):
    f=foundation;created,context=await owner(f)
    entered=asyncio.Event();events=[]
    handler=SyntheticHandler(ResourceStore.PDF,{context.owner_id},events);configure(f,handler)
    async def work():
        async with f.ops.register(context) as operation:
            entered.set();await operation.cancelled.wait()
        events.append(('operation','done'))
    task=asyncio.create_task(work());await entered.wait();await f.service.revoke(created.credential)
    await f.manager.sweep();await task
    assert events[0]==('operation','done') and rows(f)[0]['state']=='complete'


async def test_handler_order_absence_verification_and_unrelated_account_preservation(foundation):
    f=foundation;created,context=await owner(f);events=[]
    account_resource='account-sentinel'
    resources={context.owner_id,account_resource}
    configure(f,SyntheticHandler(ResourceStore.PDF,resources,events),SyntheticHandler(ResourceStore.DOCUMENT,resources,events))
    await f.service.revoke(created.credential);await f.manager.sweep()
    assert events==[('pdf','cleanup'),('document','cleanup'),('pdf','verify'),('document','verify')]
    assert resources=={account_resource} and rows(f)[0]['outcome']=='verified_absent'


@pytest.mark.parametrize('failure,category',[('cleanup','handler_failed'),('verify','verification_failed'),('verify_raise','handler_failed')])
async def test_handler_failures_retry_with_sanitized_categories(foundation,failure,category):
    f=foundation;created,context=await owner(f);events=[]
    handler=SyntheticHandler(ResourceStore.PDF,{context.owner_id},events);handler.failure=failure;configure(f,handler)
    await f.service.revoke(created.credential);await f.manager.sweep()
    job=rows(f)[0]
    assert job['state']=='retry' and job['failure']==category and job['attempts']==1
    assert job['next_attempt_at']==timestamp(f.clock)+1_000_000
    assert 'private' not in json.dumps(await f.manager.snapshot())
    handler.failure=None;f.clock.advance(1);await f.manager.sweep()
    assert rows(f)[0]['state']=='complete' and rows(f)[0]['attempts']==2


async def test_timed_out_uncooperative_handler_remains_tracked_until_really_done(foundation):
    f=foundation;created,context=await owner(f);events=[];release=asyncio.Event()
    class Uncooperative(SyntheticHandler):
        calls=0
        async def cleanup(self,target):
            self.calls+=1
            if self.calls==1:
                try:await asyncio.Event().wait()
                except asyncio.CancelledError:await release.wait()
            await super().cleanup(target)
    handler=Uncooperative(ResourceStore.PDF,{context.owner_id},events);configure(f,handler)
    await f.service.revoke(created.credential);await f.manager.sweep()
    assert rows(f)[0]['failure']=='handler_timeout' and f.manager.diagnostics()['unfinished_handlers']==1
    f.clock.advance(1);await f.manager.sweep()
    assert handler.calls==1 and rows(f)[0]['failure']=='writers_active'
    tasks=list(f.manager._handlers_running);release.set();await asyncio.gather(*tasks)
    f.clock.advance(2);await f.manager.sweep()
    assert rows(f)[0]['state']=='complete'


async def test_retry_backoff_bounded_and_persists_across_repository_reopen(foundation):
    f=foundation;created,_=await owner(f);await f.service.revoke(created.credential)
    for delay in (1,2,4,4,4):
        claim=await f.journal.claim();assert claim
        assert await f.journal.retry(claim,FailureCategory.HANDLER,base_seconds=1,max_seconds=4)
        assert rows(f)[0]['next_attempt_at']==timestamp(f.clock)+delay*1_000_000
        await f.repo.close();await f.repo.initialize()
        assert await f.journal.claim() is None
        f.clock.advance(delay)
    assert rows(f)[0]['attempts']==5 and rows(f)[0]['state']=='retry'


@pytest.mark.parametrize('terminal',['expire','revoke'])
async def test_transactional_write_fence_rejects_stale_context_without_renewal(foundation,terminal):
    f=foundation;created,context=await owner(f)
    with sqlite3.connect(f.repo.path) as db:db.execute('CREATE TABLE synthetic_resources(owner_id TEXT,value TEXT)')
    def write(db,owner_id):
        db.execute('INSERT INTO synthetic_resources VALUES(?,?)',(owner_id,'synthetic'));return True
    assert await f.repo.fenced_write(context,f.clock,write)
    if terminal=='expire':f.clock.advance(3600)
    else:await f.service.revoke(created.credential)
    with pytest.raises(HTTPException):await f.repo.fenced_write(context,f.clock,write)
    with sqlite3.connect(f.repo.path) as db:
        assert db.execute('SELECT COUNT(*) FROM synthetic_resources').fetchone()[0]==1
        assert db.execute('SELECT last_activity_at FROM anonymous_sessions').fetchone()[0]==timestamp(lambda:created.session.created_at)
    assert rows(f)[0]['state']=='pending'


async def test_operation_before_work_commit_delivery_boundaries(foundation):
    f=foundation;created,context=await owner(f)
    with sqlite3.connect(f.repo.path) as db:db.execute('CREATE TABLE synthetic_resources(owner_id TEXT,value TEXT)')
    async with f.ops.register(context) as operation:
        assert await operation.checkpoint()
        await operation.sqlite_write(lambda db,key:db.execute('INSERT INTO synthetic_resources VALUES(?,?)',(key,'synthetic')).rowcount)
        await f.service.revoke(created.credential)
        with pytest.raises(HTTPException):await operation.checkpoint()
        with pytest.raises(HTTPException):await operation.sqlite_write(lambda db,key:pytest.fail('late mutation'))


async def test_fence_and_revocation_serialize_across_sqlite_connections(foundation):
    f=foundation;created,context=await owner(f)
    other=SessionRepository(f.repo.path);await other.initialize()
    other_service=AnonymousSessionService(other,clock=f.clock)
    entered,release=Event(),Event()
    with sqlite3.connect(f.repo.path) as db:db.execute('CREATE TABLE synthetic_resources(owner_id TEXT,value TEXT)')
    def write(db,key):
        entered.set();assert release.wait(2)
        db.execute('INSERT INTO synthetic_resources VALUES(?,?)',(key,'synthetic'))
    task=asyncio.create_task(f.repo.fenced_write(context,f.clock,write))
    assert await asyncio.to_thread(entered.wait,2)
    revocation=asyncio.create_task(other_service.revoke(created.credential))
    release.set()
    try:
        await task;await revocation
        with pytest.raises(HTTPException):await f.repo.fenced_write(context,f.clock,lambda db,key:None)
        with sqlite3.connect(f.repo.path) as db:assert db.execute('SELECT COUNT(*) FROM synthetic_resources').fetchone()[0]==1
    finally:release.set();await other.close()


async def test_database_lock_contention_fails_closed_without_false_revocation(foundation):
    f=foundation;created,context=await owner(f);f.repo.busy_timeout_ms=10
    with sqlite3.connect(f.repo.path,isolation_level=None) as blocker:
        blocker.execute('BEGIN IMMEDIATE')
        with pytest.raises(SessionStoreUnavailable):await f.service.revoke(created.credential)
        blocker.rollback()
    assert await f.service.lookup_active(created.credential) is not None and not rows(f)


async def test_sweep_storage_failure_does_not_crash_and_recovers(foundation,monkeypatch):
    f=foundation;created,_=await owner(f);f.clock.advance(3600)
    original=f.journal.recover
    async def broken(**kwargs):raise SessionStoreUnavailable()
    monkeypatch.setattr(f.journal,'recover',broken)
    assert await f.manager.sweep() is False and f.manager.diagnostics()['storage_failures']==1
    monkeypatch.setattr(f.journal,'recover',original)
    assert await f.manager.sweep() and rows(f)[0]['state']=='complete'


async def test_operation_storage_failure_signals_cancellation(foundation,monkeypatch):
    f=foundation;_,context=await owner(f)
    async with f.ops.register(context) as operation:
        async def broken(owner_id):raise SessionStoreUnavailable()
        monkeypatch.setattr(f.service,'lookup_active_owner',broken)
        await f.ops.poll()
        assert operation.cancelled.is_set()


async def test_shutdown_during_active_sweep_preserves_retry_obligation(foundation):
    f=foundation;entered=asyncio.Event();tick=asyncio.Event();wait_entered=asyncio.Event()
    async def wait(seconds):wait_entered.set();await tick.wait()
    class Held(SyntheticHandler):
        async def cleanup(self,target):entered.set();await asyncio.Event().wait()
    handler=Held(ResourceStore.PDF,set(),[])
    configure(f,handler,wait=wait)
    await f.manager.start();await wait_entered.wait()
    created,_=await owner(f);await f.service.revoke(created.credential)
    tick.set();await entered.wait()
    await f.manager.stop()
    assert rows(f)[0]['state']=='retry' and rows(f)[0]['failure']=='shutdown'
    assert all(task.done() for task in f.manager._tasks)


async def test_shutdown_signals_operations_bounds_wait_and_denies_new_work(foundation):
    f=foundation;_,context=await owner(f)
    async with f.ops.register(context) as operation:
        start=perf_counter()
        assert await f.manager.stop() is False
        assert perf_counter()-start<1 and operation.cancelled.is_set()
        with pytest.raises(HTTPException):
            async with f.ops.register(context):pytest.fail('shutdown admitted registration')
    assert f.ops.active_count==0


async def test_abrupt_process_exit_recovers_expired_claim_without_graceful_shutdown(tmp_path):
    path=tmp_path/'crash-private'/'sessions.sqlite3'
    script='''
import asyncio,os,sys
from pathlib import Path
from datetime import datetime,timezone
from app.sessions.repository import SessionRepository
from app.sessions.service import AnonymousSessionService
from app.sessions.journal import CleanupJournal
async def main():
    clock=lambda:datetime(2030,1,1,tzinfo=timezone.utc)
    repo=SessionRepository(Path(sys.argv[1]));await repo.initialize()
    service=AnonymousSessionService(repo,clock=clock)
    created=await service.create();await service.revoke(created.credential)
    assert await CleanupJournal(repo,clock).claim(lease_seconds=1)
    os._exit(0)
asyncio.run(main())
'''
    result=await asyncio.to_thread(subprocess.run,[sys.executable,'-c',script,str(path)],capture_output=True,timeout=10)
    assert result.returncode==0
    repo=SessionRepository(path);await repo.initialize();clock=Clock();clock.advance(2)
    journal=CleanupJournal(repo,clock)
    try:
        assert await journal.recover(retry_seconds=1)==1
        clock.advance(1);claim=await journal.claim()
        assert claim.attempts==2 and await journal.complete(claim,no_stores=True)
    finally:await repo.close()


async def test_content_free_observability_has_no_owner_credentials_or_private_payload(foundation):
    f=foundation;created,context=await owner(f)
    await f.service.revoke(created.credential);f.clock.advance(2)
    snapshot=await f.manager.snapshot()
    assert snapshot['journal']['pending']==1 and snapshot['journal']['oldest_pending_seconds']==2
    value=json.dumps(snapshot)
    assert created.credential not in value and context.owner_id not in value
    assert 'credential_digest' not in value and 'private' not in value
    assert set(snapshot['journal'])=={'pending','claimed','retry','complete','oldest_pending_seconds','pending_attempts'}


@pytest.mark.parametrize('mode',['missing','duplicate','wrong_type'])
async def test_required_store_inventory_must_be_explicit_and_complete(foundation,mode):
    f=foundation;handler=SyntheticHandler(ResourceStore.PDF,set(),[])
    handlers=[handler] if mode!='duplicate' else [handler,handler]
    required={ResourceStore.PDF} if mode!='missing' else {ResourceStore.PDF,ResourceStore.VECTOR}
    if mode=='wrong_type':handler.store='pdf'
    with pytest.raises(ValueError):SessionLifecycle(f.service,f.ops,handlers=handlers,required_stores=required)


async def test_fenced_mutation_cannot_be_async_and_rolls_back_failure(foundation):
    f=foundation;_,context=await owner(f)
    async def mutation(db,key):pass
    with pytest.raises(ValueError):await f.repo.fenced_write(context,f.clock,mutation)
    assert await f.service.lookup_active_owner(context.owner_id) is not None


async def test_automatic_operation_monitor_signals_expiry_without_cleanup_sweep(foundation):
    f=foundation;_,context=await owner(f)
    async with f.ops.register(context) as operation:
        f.clock.advance(3600)
        monitor=asyncio.create_task(f.ops.monitor())
        try:
            await asyncio.wait_for(operation.cancelled.wait(),1)
            assert f.manager.diagnostics()['sweeps']==0
        finally:
            monitor.cancel();await asyncio.gather(monitor,return_exceptions=True)


async def test_completed_metadata_retention_never_purges_unfinished_obligations(foundation):
    f=foundation
    items=[(await owner(f))[0] for _ in range(5)]
    for item in items:await f.service.revoke(item.credential)
    claims=[await f.journal.claim() for _ in range(4)]
    for claim in claims[:2]:assert await f.journal.complete(claim,no_stores=True)
    assert await f.journal.retry(claims[2],FailureCategory.HANDLER)
    # fourth is still claimed; fifth pending. Only confirmed completion can purge.
    assert await f.journal.purge_completed(retention_seconds=3600)==0
    f.clock.advance(3600)
    assert await f.journal.purge_completed(retention_seconds=3600,limit=1)==1
    assert await f.journal.purge_completed(retention_seconds=3600,limit=1)==1
    assert await f.journal.purge_completed(retention_seconds=3600)==0
    assert {row['state'] for row in rows(f)}=={'claimed','retry','pending'}
    for item in items:assert await f.service.lookup_active(item.credential) is None


async def test_final_verification_catches_resources_recreated_by_later_handler(foundation):
    f=foundation;created,context=await owner(f);resources={context.owner_id};events=[]
    first=SyntheticHandler(ResourceStore.PDF,resources,events)
    class Recreates(SyntheticHandler):
        async def cleanup(self,target):
            await super().cleanup(target)
            resources.add(target.owner_id)
    second=Recreates(ResourceStore.DOCUMENT,set(),events)
    configure(f,first,second)
    await f.service.revoke(created.credential);await f.manager.sweep()
    assert rows(f)[0]['state']=='retry' and rows(f)[0]['failure']=='verification_failed'
    assert context.owner_id in resources


async def test_fence_rolls_back_mutation_crossing_expiry_and_commits_terminal_eligibility(foundation):
    f=foundation;created,context=await owner(f)
    with sqlite3.connect(f.repo.path) as db:db.execute('CREATE TABLE synthetic_resources(owner_id TEXT,value TEXT)')
    def mutation(db,key):
        db.execute('INSERT INTO synthetic_resources VALUES(?,?)',(key,'synthetic'))
        f.clock.advance(3600)
    with pytest.raises(HTTPException):await f.repo.fenced_write(context,f.clock,mutation)
    with sqlite3.connect(f.repo.path) as db:
        assert db.execute('SELECT COUNT(*) FROM synthetic_resources').fetchone()[0]==0
        assert db.execute('SELECT expired_at IS NOT NULL FROM anonymous_sessions').fetchone()[0]==1
    assert rows(f)[0]['state']=='pending' and await f.service.lookup_active(created.credential) is None


async def test_failed_fenced_mutation_rolls_back_all_resource_changes(foundation):
    f=foundation;_,context=await owner(f)
    with sqlite3.connect(f.repo.path) as db:db.execute('CREATE TABLE synthetic_resources(owner_id TEXT,value TEXT)')
    def mutation(db,key):
        db.execute('INSERT INTO synthetic_resources VALUES(?,?)',(key,'synthetic'))
        raise RuntimeError('synthetic transaction failure')
    with pytest.raises(RuntimeError):await f.repo.fenced_write(context,f.clock,mutation)
    with sqlite3.connect(f.repo.path) as db:assert db.execute('SELECT COUNT(*) FROM synthetic_resources').fetchone()[0]==0
