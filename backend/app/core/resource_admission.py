"""Bounded process-local execution and disk admission."""

import asyncio
from collections import Counter, deque
from contextlib import asynccontextmanager, contextmanager
import os
from pathlib import Path
import shutil
from threading import BoundedSemaphore, Lock

from anyio import CancelScope
from fastapi import HTTPException
from app.research.runtime import current_attempt


class ResourceOverload(HTTPException):
    def __init__(self, code, message):
        super().__init__(503, {"code": code, "message": message},
                         headers={"Retry-After": "1", "Cache-Control": "no-store"})


class AdmissionPool:
    """One queued claim per owner, with FIFO order among eligible owners."""

    def __init__(self, stage, running, per_owner, waiting, timeout):
        self.stage = stage
        self.running = running
        self.per_owner = per_owner
        self.waiting = waiting
        self.timeout = timeout
        self.active = Counter()
        self._pending = deque()

    def _available(self, owner):
        return self.active.total() < self.running and self.active[owner] < self.per_owner

    def _dispatch(self):
        for entry in tuple(self._pending):
            owner, ready = entry
            if self._available(owner):
                self._pending.remove(entry)
                self.active[owner] += 1
                ready.set_result(None)

    def _release(self, owner):
        self.active[owner] -= 1
        if not self.active[owner]:
            del self.active[owner]
        self._dispatch()

    def _overload(self):
        return ResourceOverload(f"{self.stage}_capacity", f"{self.stage.capitalize()} capacity is busy. Try again shortly.")

    async def _acquire(self, owner, cancelled):
        from app.ownership import denied

        if cancelled is not None and cancelled.is_set():
            raise denied()
        if self._available(owner):
            self.active[owner] += 1
            return
        if len(self._pending) >= self.waiting or any(key == owner for key, _ in self._pending):
            raise self._overload()
        ready = asyncio.get_running_loop().create_future()
        entry = (owner, ready)
        self._pending.append(entry)
        stop = asyncio.create_task(cancelled.wait()) if cancelled is not None else None
        try:
            async with asyncio.timeout(self.timeout):
                await asyncio.wait((ready, stop) if stop else (ready,), return_when=asyncio.FIRST_COMPLETED)
            if cancelled is not None and cancelled.is_set():
                raise denied()
        except BaseException as exc:
            if ready.done():
                self._release(owner)
            else:
                self._pending.remove(entry)
            if isinstance(exc, TimeoutError):
                attempt = current_attempt.get()
                if attempt is not None:
                    attempt.reject({"parser": "parse", "embedding": "embed"}.get(self.stage, self.stage),
                                   "wait_timeout")
                raise self._overload() from None
            raise
        finally:
            if stop is not None:
                stop.cancel()

    @asynccontextmanager
    async def claim(self, owner, cancelled=None):
        await self._acquire(owner, cancelled)
        try:
            yield
        finally:
            self._release(owner)


class DiskAdmission:
    """Reserve projected incremental bytes on the backing device."""

    def __init__(self, minimum_free):
        self.minimum_free = minimum_free
        self._reserved = Counter()
        self._lock = Lock()

    @staticmethod
    def _filesystem(path):
        candidate = Path(path).absolute()
        while True:
            try:
                info = candidate.stat()
                return info.st_dev, shutil.disk_usage(candidate).free
            except FileNotFoundError:
                if candidate.parent == candidate:
                    raise
                candidate = candidate.parent

    @contextmanager
    def reserve(self, path, amount):
        with self._lock:
            try:
                device, free = self._filesystem(path)
            except OSError:
                raise ResourceOverload("storage_capacity", "Storage capacity could not be verified.") from None
            if free - self._reserved[device] - amount < self.minimum_free:
                raise ResourceOverload("storage_capacity", "Storage capacity is temporarily unavailable. Try again shortly.")
            self._reserved[device] += amount
        try:
            yield
        finally:
            with self._lock:
                self._reserved[device] -= amount
                if not self._reserved[device]:
                    del self._reserved[device]


class ResourceAdmission:
    def __init__(self, settings):
        def pool(stage, running, per_owner):
            return AdmissionPool(stage, running, per_owner,
                                 settings.resource_queue_length, settings.resource_queue_timeout_seconds)

        self.index = pool("index", settings.index_max_concurrent, settings.index_max_per_session)
        self.parser = pool("parser", settings.parser_max_concurrent, settings.parser_max_per_session)
        self.embedding = pool("embedding", settings.embedding_max_concurrent, settings.embedding_max_per_session)
        self.query = pool("query", settings.anonymous_query_concurrency, settings.query_max_per_session)
        self.disk = DiskAdmission(settings.resource_minimum_free_bytes)
        self._index_requests = BoundedSemaphore(settings.index_max_concurrent + settings.resource_queue_length + 2)

    @contextmanager
    def index_request(self):
        # Bound requests still authenticating separately from the work queue.
        if not self._index_requests.acquire(blocking=False):
            raise self.index._overload()
        try:
            yield
        finally:
            self._index_requests.release()


@contextmanager
def private_runtime_lease(root):
    """Serialize app lifetimes sharing this private Linux directory."""
    import fcntl

    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Private resource storage already has an application owner or cannot be locked.") from None
        yield
    finally:
        os.close(descriptor)
