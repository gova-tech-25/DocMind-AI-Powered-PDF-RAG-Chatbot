"""Bounded process-local cooperative cancellation, never a distributed lease."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException

from app.ownership import OwnerType, denied, require_identity


class SessionOperation:
    def __init__(self, coordinator, owner):
        self._coordinator = coordinator
        self._owner = owner
        self.cancelled = asyncio.Event()
        self.done = asyncio.Event()

    @property
    def owner(self):
        return self._owner

    async def checkpoint(self):
        """Before work and data delivery; no renewal, no atomic external write."""
        if self.cancelled.is_set():
            raise denied()
        current = await self._coordinator.authorizer.revalidate(self._owner)
        if self.cancelled.is_set():
            raise denied()
        self._owner = current
        return current

    async def sqlite_write(self, mutation):
        owner = await self.checkpoint()
        service = self._coordinator.authorizer.service
        return await service.repository.fenced_write(owner,service.clock,mutation)


class OperationCoordinator:
    def __init__(self, authorizer, *, max_operations=128, max_per_owner=8, poll_seconds=1, on_terminal=None):
        if (type(max_operations) is not int or type(max_per_owner) is not int
                or not 1 <= max_per_owner <= max_operations <= 1024 or not 0.05 <= poll_seconds <= 60):
            raise ValueError("Use bounded operation coordination settings.")
        self.authorizer = authorizer
        self.max_operations = max_operations
        self.max_per_owner = max_per_owner
        self.poll_seconds = poll_seconds
        self.on_terminal = on_terminal
        self._operations = set()
        self._available = asyncio.Event()
        self._closed = False
        self.notifications = 0
        self.drain_timeouts = 0

    @property
    def active_count(self):
        return len(self._operations)

    @asynccontextmanager
    async def register(self, owner):
        require_identity(owner)
        if owner.owner_type != OwnerType.SESSION:
            raise denied()
        if self._closed:
            raise denied()
        count = sum(op.owner.owner_id==owner.owner_id for op in self._operations)
        if len(self._operations)>=self.max_operations or count>=self.max_per_owner:
            raise HTTPException(503,{"code":"operation_capacity","message":"Session operations are busy."},
                                headers={"Retry-After":"1","Cache-Control":"no-store"})
        operation = SessionOperation(self,owner)
        self._operations.add(operation)
        self._available.set()
        try:
            # Reserve before entering the SQLite wait path. The owner is
            # revalidated before any protected work begins.
            await operation.checkpoint()
            yield operation
        finally:
            self._operations.discard(operation)
            operation.done.set()
            if not self._operations:
                self._available.clear()

    def terminate(self, owner_id):
        """Called on the event loop after a durable terminal transition."""
        if self.on_terminal is not None:
            self.on_terminal(owner_id)
        for operation in tuple(self._operations):
            if operation.owner.owner_id == owner_id and not operation.cancelled.is_set():
                operation.cancelled.set()
                self.notifications = min(self.notifications+1,2**63-1)

    async def poll(self):
        # Group by owner; a maximum of max_operations identities, no credential cache.
        owners = {operation.owner.owner_id:operation.owner for operation in self._operations}
        for owner in owners.values():
            try:
                await self.authorizer.revalidate(owner)
            except HTTPException:
                self.terminate(owner.owner_id)  # Includes storage unavailable: fail closed.

    async def monitor(self):
        while not self._closed:
            await self._available.wait()
            if self._closed:
                break
            await self.poll()
            await asyncio.sleep(self.poll_seconds)

    async def _drain(self, operations, timeout):
        if not operations:
            return True
        try:
            await asyncio.wait_for(asyncio.gather(*(operation.done.wait() for operation in operations)),timeout)
            return True
        except TimeoutError:
            self.drain_timeouts = min(self.drain_timeouts+1,2**63-1)
            return False

    async def cancel_and_drain(self, owner_id, *, timeout):
        self.terminate(owner_id)
        return await self._drain([op for op in self._operations if op.owner.owner_id==owner_id],timeout)

    async def close(self, *, timeout):
        self._closed = True
        self._available.set()
        for op in tuple(self._operations):
            self.terminate(op.owner.owner_id)
        return await self._drain(tuple(self._operations),timeout)
