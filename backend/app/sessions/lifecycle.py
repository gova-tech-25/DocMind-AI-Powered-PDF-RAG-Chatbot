"""Single-process expiration and durable cleanup orchestration; no account handlers."""

import asyncio
from dataclasses import dataclass
from enum import StrEnum
import math
from typing import Protocol

from app.ownership import OwnerType
from app.sessions.journal import CleanupJournal, FailureCategory
from app.sessions.repository import SessionStoreUnavailable
from app.utils.logging import get_logger

logger = get_logger(__name__)


class ResourceStore(StrEnum):
    PDF = "pdf"
    PARTIAL_UPLOAD = "partial_upload"
    DOCUMENT = "document"
    CONVERSATION = "conversation"
    MESSAGE = "message"
    VECTOR = "vector"
    INGESTION = "ingestion"
    TEMPORARY = "temporary"


@dataclass(frozen=True, slots=True, init=False)
class CleanupTarget:
    owner_type: OwnerType
    owner_id: str

    def __init__(self, *args, **kwargs):
        raise TypeError("Cleanup targets must originate from a current terminal claim.")


class CleanupHandler(Protocol):
    store: ResourceStore

    async def cleanup(self, target: CleanupTarget) -> None: ...

    async def verify_absent(self, target: CleanupTarget) -> bool: ...


class CleanupFailure(Exception):
    def __init__(self, category: FailureCategory):
        self.category = category
        super().__init__(category.value)


class SessionLifecycle:
    def __init__(self, service, operations, *, sweep_seconds=60, batch_size=25,
                 drain_seconds=2, handler_seconds=5, retry_seconds=5, retry_max_seconds=3600,
                 handlers=(), required_stores=frozenset(), wait=asyncio.sleep, retention_seconds=86400,
                 remove_resources=False, document_recovery=None):
        if (not 0.05 <= sweep_seconds <= 3600 or type(batch_size) is not int or not 1 <= batch_size <= 1000
                or not 0 < drain_seconds <= 30 or not 0 < handler_seconds <= 30
                or not 0 < retry_seconds <= retry_max_seconds <= 86400 or not 3600 <= retention_seconds <= 604800):
            raise ValueError("Use bounded lifecycle settings.")
        stores = [handler.store for handler in handlers]
        if (any(type(store) is not ResourceStore for store in stores)
                or any(type(store) is not ResourceStore for store in required_stores)
                or len(set(stores))!=len(stores) or set(stores)!=set(required_stores)):
            raise ValueError("Every required anonymous store needs exactly one cleanup handler.")
        self.service = service
        self.operations = operations
        self.journal = CleanupJournal(service.repository,lambda:service.clock())
        self.sweep_seconds = sweep_seconds
        self.batch_size = batch_size
        self.drain_seconds = drain_seconds
        self.handler_seconds = handler_seconds
        self.retry_seconds = retry_seconds
        self.retry_max_seconds = retry_max_seconds
        self.handlers = tuple(handlers)  # Explicit order is the adapter contract.
        self.remove_resources = remove_resources
        self.document_recovery = document_recovery
        if remove_resources and not {ResourceStore.PDF, ResourceStore.VECTOR} <= set(stores):
            raise ValueError("SQLite cleanup requires both external storage checks.")
        self.wait = wait
        self.retention_seconds = retention_seconds
        self.lease_seconds = max(30,math.ceil(drain_seconds+2*handler_seconds*len(handlers)+5))
        self._sweep_lock = asyncio.Lock()
        self._stopping = False
        self._tasks = []
        self._handlers_running = {}  # Task references only; never copied resource contents.
        self._counts = {key:0 for key in ('sweeps','overlap_skipped','expiration_candidates','recovered','claims',
                                         'completed','retries','storage_failures','handler_failures','purged',
                                         'reopened_unverified','document_recovered','document_deferred',
                                         'document_unresolved')}

    def _count(self, key, amount=1):
        self._counts[key] = min(self._counts[key]+amount,2**63-1)

    def diagnostics(self):
        return {**self._counts,'active_operations':self.operations.active_count,
                'cancellation_notifications':self.operations.notifications,
                'drain_timeouts':self.operations.drain_timeouts,
                'unfinished_handlers':len(self._handlers_running)}

    async def snapshot(self):
        return {**self.diagnostics(),'journal':await self.journal.diagnostics()}

    def _handler_done(self, task):
        self._handlers_running.pop(task,None)
        if not task.cancelled():
            task.exception()  # Retrieve, never log sensitive exception payloads.

    async def _bounded_handler(self, claim, coroutine):
        task = asyncio.create_task(coroutine)
        self._handlers_running[task] = claim.owner_id
        task.add_done_callback(self._handler_done)
        try:
            done,_ = await asyncio.wait({task},timeout=self.handler_seconds)
            if not done:
                task.cancel()
                raise CleanupFailure(FailureCategory.TIMEOUT)
            try:
                return task.result()
            except asyncio.CancelledError:
                raise CleanupFailure(FailureCategory.HANDLER) from None
            except Exception:
                raise CleanupFailure(FailureCategory.HANDLER) from None
        except asyncio.CancelledError:
            task.cancel()
            raise

    async def attempt(self, claim):
        try:
            if not await self.journal.current(claim):
                return False
            # A previously timed-out handler can still be running. Bound
            # external cleanup to one worker, even across distinct owners.
            if self._handlers_running:
                raise CleanupFailure(FailureCategory.DRAIN)
            if not await self.operations.cancel_and_drain(claim.owner_id,timeout=self.drain_seconds):
                raise CleanupFailure(FailureCategory.DRAIN)
            target = object.__new__(CleanupTarget)
            object.__setattr__(target,'owner_type',OwnerType.SESSION)
            object.__setattr__(target,'owner_id',claim.owner_id)
            for handler in self.handlers:
                if self._stopping or not await self.journal.current(claim):
                    raise CleanupFailure(FailureCategory.SHUTDOWN)
                await self._bounded_handler(claim,handler.cleanup(target))
            # Verify every store AFTER all handlers: a later handler may affect
            # an earlier store. An intermediate absence check is insufficient.
            for handler in self.handlers:
                if self._stopping or not await self.journal.current(claim):
                    raise CleanupFailure(FailureCategory.SHUTDOWN)
                if await self._bounded_handler(claim,handler.verify_absent(target)) is not True:
                    raise CleanupFailure(FailureCategory.VERIFY)
            completed = await self.journal.complete(claim, no_stores=not self.handlers,
                                                    remove_resources=self.remove_resources)
            if completed:
                self._count('completed')
            elif await self.journal.retry(claim, FailureCategory.VERIFY,
                                          base_seconds=self.retry_seconds,
                                          max_seconds=self.retry_max_seconds):
                self._count('retries')
            return completed
        except CleanupFailure as failure:
            self._count('handler_failures')
            if await self.journal.retry(claim,failure.category,base_seconds=self.retry_seconds,
                                        max_seconds=self.retry_max_seconds):
                self._count('retries')
            return False
        except SessionStoreUnavailable:
            self._count('storage_failures')
            if await self.journal.retry(claim, FailureCategory.HANDLER, base_seconds=self.retry_seconds,
                                        max_seconds=self.retry_max_seconds):
                self._count('retries')
            return False
        except asyncio.CancelledError:
            # Preserve the obligation even if shutdown interrupted an active claim.
            await self.journal.retry(claim,FailureCategory.SHUTDOWN,base_seconds=self.retry_seconds,
                                     max_seconds=self.retry_max_seconds)
            raise

    async def sweep(self):
        if self._stopping:
            return False
        if self._sweep_lock.locked():
            self._count('overlap_skipped')
            return False
        async with self._sweep_lock:
            self._count('sweeps')
            try:
                if self.remove_resources:
                    self._count('reopened_unverified', await self.journal.reopen_unverified(limit=self.batch_size))
                self._count('recovered',await self.journal.recover(limit=self.batch_size,retry_seconds=self.retry_seconds))
                candidates = await self.service.expired_sessions(limit=self.batch_size)
                self._count('expiration_candidates',len(candidates))
                for session in candidates:
                    self.operations.terminate(session.owner_id)
                for _ in range(self.batch_size):
                    if self._stopping:
                        break
                    claim = await self.journal.claim(lease_seconds=self.lease_seconds)
                    if claim is None:
                        break
                    self._count('claims')
                    await self.attempt(claim)
                    if self._handlers_running:
                        break
                self._count('purged',await self.journal.purge_completed(
                    retention_seconds=self.retention_seconds,limit=self.batch_size,
                    require_verified=self.remove_resources))
                if self.document_recovery is not None and not self._stopping and not self._handlers_running:
                    recovered = await self.document_recovery.step(limit=self.batch_size)
                    for source, counter in (("completed", "document_recovered"), ("deferred", "document_deferred"),
                                            ("unresolved", "document_unresolved")):
                        self._count(counter, recovered[source])
                logger.info("Anonymous lifecycle sweep: {}",self.diagnostics())
                return True
            except SessionStoreUnavailable:
                self._count('storage_failures')
                logger.warning("Anonymous lifecycle storage unavailable; obligations retained")
                return False

    async def _monitor(self):
        while not self._stopping:
            await self.wait(self.sweep_seconds)
            try:
                await self.sweep()
            except Exception:
                self._count('handler_failures')
                logger.warning("Anonymous lifecycle sweep interrupted; obligations retained")

    async def start(self):
        if self._tasks or self._stopping:
            raise RuntimeError("Lifecycle workers may only start once.")
        await self.sweep()  # Reconcile startup even after an ungraceful prior exit.
        self._tasks = [asyncio.create_task(self._monitor()),asyncio.create_task(self.operations.monitor())]

    @property
    def idle(self):
        return (not self.operations.active_count and not self._handlers_running
                and not self._sweep_lock.locked() and all(task.done() for task in self._tasks))

    async def stop(self):
        self._stopping = True
        pending = set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            done,pending = await asyncio.wait(self._tasks,timeout=self.drain_seconds+1)
            for task in done:
                if not task.cancelled():
                    task.exception()
            if pending:
                logger.warning("Anonymous lifecycle shutdown has unfinished coordination")
        drained = await self.operations.close(timeout=self.drain_seconds)
        for task in tuple(self._handlers_running):
            task.cancel()
        logger.info("Anonymous lifecycle shutdown: {}",self.diagnostics())
        return drained and not self._handlers_running and not pending
