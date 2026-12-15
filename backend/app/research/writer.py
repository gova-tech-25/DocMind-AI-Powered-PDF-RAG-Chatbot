"""Bounded, best-effort research writer owned by the application lifespan."""

import asyncio
import logging
import sqlite3
from collections import Counter, deque
from pathlib import Path
from threading import Condition, Thread
from time import monotonic
from uuid import uuid4

from app.research.contract import Observation
from app.research.store import BATCH_SIZE, ResearchCapacity, open_store

logger = logging.getLogger(__name__)
COUNTER_LIMIT = 2**31 - 1
RETRY_SECONDS = 2
SHUTDOWN_SECONDS = 2
QUEUE_SIZE = 1024
RETENTION_SECONDS = 60


class ResearchWriter:
    def __init__(self, root: Path, *, protected=(), queue_size=QUEUE_SIZE, **store_options):
        if type(queue_size) is not int or not 1 <= queue_size <= QUEUE_SIZE:
            raise ValueError("Invalid research queue limit")
        self._root = root
        self._options = {"protected": protected, **store_options}
        self._queue = deque()
        self._queue_size = queue_size
        self._signal = Condition()
        self._counts = Counter()
        self._unflushed = Counter()
        self._stop_at = None
        self._pending = ()
        self._in_doubt = False
        self._health = None
        self._thread = Thread(target=self._run, name="docmind-research", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _count_locked(self, key, value=1):
        for counter in (self._counts, self._unflushed):
            counter[key] = min(COUNTER_LIMIT, counter[key] + value)

    def offer(self, observation: Observation) -> bool:
        """No asyncio scheduling, storage access or wait for capacity."""
        with self._signal:
            self._count_locked("offered")
            if self._stop_at is not None:
                self._count_locked("shutdown")
                return False
            try:
                if type(observation) is not Observation:
                    raise ValueError
                observation.validate()
            except ValueError:
                self._count_locked("invalid")
                return False
            if len(self._queue) >= self._queue_size:
                self._count_locked("queue_full")
                return False
            self._queue.append(observation)
            self._count_locked("accepted")
            self._signal.notify()
            return True

    def counts(self) -> dict:
        with self._signal:
            return dict(self._counts)

    def projection_failed(self):
        """Count a local delivery failure without offering another observation."""
        with self._signal:
            self._count_locked("writer_unavailable")

    def stop(self) -> None:
        with self._signal:
            if self._stop_at is None:
                self._stop_at = monotonic() + SHUTDOWN_SECONDS
            self._signal.notify_all()

    async def wait(self) -> bool:
        """Bound the caller's wait without interrupting an in-progress commit."""
        self.stop()
        while self._thread.is_alive() and monotonic() < self._stop_at:
            await asyncio.sleep(min(0.02, max(0, self._stop_at - monotonic())))
        if self._thread.is_alive():
            with self._signal:
                self._discard_queue_locked()
            logger.warning("Research writer exceeded its shutdown budget; in-flight outcome may be unknown")
            return False
        return True

    def _discard_queue_locked(self):
        if self._queue:
            self._count_locked("shutdown", len(self._queue))
            self._queue.clear()

    def _done(self):
        with self._signal:
            if self._stop_at is not None and monotonic() >= self._stop_at:
                self._discard_queue_locked()
                if self._pending:
                    self._count_locked("write_outcome_unknown" if self._in_doubt else "shutdown", len(self._pending))
                    self._pending = ()
                return True
            return (self._stop_at is not None and not self._queue and not self._pending
                    and not self._health and not self._unflushed)

    def _next_batch(self):
        with self._signal:
            if not self._pending and self._queue:
                self._pending = tuple(self._queue.popleft() for _ in range(min(BATCH_SIZE, len(self._queue))))
                self._retry_by = monotonic() + RETRY_SECONDS
                self._in_doubt = False

    def _discard_failed_batch(self, exc, *, force=False):
        if not self._pending or (not force and monotonic() < self._retry_by):
            return
        if self._in_doubt:
            reason = "write_outcome_unknown"
        elif _at_capacity(exc):
            reason = "capacity"
        else:
            reason = "writer_unavailable"
        with self._signal:
            self._count_locked(reason, len(self._pending))
            self._pending = ()

    def _flush_health(self, store):
        if self._health is None:
            with self._signal:
                if self._unflushed:
                    self._health = (uuid4(), dict(self._unflushed))
                    self._unflushed.clear()
        if self._health is not None:
            store.record_health(*self._health)
            self._health = None

    def _drain(self, store):
        prune_at = flush_at = 0.0
        while not self._done():
            now = monotonic()
            if now >= prune_at:
                prune_at = now + (0.1 if store.prune() else RETENTION_SECONDS)
            self._next_batch()
            if self._pending:
                try:
                    counts = store.write(self._pending)
                except Exception as exc:
                    exhausted = _at_capacity(exc)
                    base_code = (getattr(exc, "sqlite_errorcode", 0) or 0) & 0xff
                    if not exhausted and base_code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                                                           sqlite3.SQLITE_CONSTRAINT):
                        self._in_doubt = True
                    self._discard_failed_batch(exc, force=exhausted)
                    if not exhausted:
                        raise
                    # Avoid dropping many batches at full speed against a saturated store.
                    with self._signal:
                        self._signal.wait(timeout=0.25)
                else:
                    with self._signal:
                        for key, value in counts.items():
                            self._count_locked(key, value)
                    self._pending = ()
            if now >= flush_at or self._stop_at is not None:
                self._flush_health(store)
                flush_at = now + 1
            with self._signal:
                if not self._queue and self._stop_at is None:
                    self._signal.wait(timeout=min(1, max(0, prune_at - monotonic())))

    def _run(self):
        unavailable = False
        backoff = 0.05
        while not self._done():
            try:
                with open_store(self._root, **self._options) as store:
                    if unavailable:
                        logger.info("Research persistence reopened")
                    self._drain(store)
            except Exception as exc:
                # Never leak SQLite, filesystem or configuration details in exception text.
                if not unavailable:
                    logger.warning("Research persistence unavailable; RAG continues")
                unavailable = True
                self._next_batch()
                if self._pending:
                    with self._signal:
                        self._count_locked("retry")
                self._discard_failed_batch(exc)
                with self._signal:
                    # Notifications from producers must not shorten outage backoff.
                    self._signal.wait_for(lambda: self._stop_at is not None, timeout=backoff)
                if self._stop_at is not None:
                    # Avoid a tight retry loop while a broken store is shutting down.
                    with self._signal:
                        self._signal.wait_for(lambda: monotonic() >= self._stop_at,
                                              timeout=min(backoff, max(0, self._stop_at - monotonic())))
                backoff = min(1, backoff * 2)


def _at_capacity(exc):
    return isinstance(exc, ResearchCapacity) or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
