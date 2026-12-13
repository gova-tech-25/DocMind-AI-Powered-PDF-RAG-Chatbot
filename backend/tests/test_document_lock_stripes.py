"""Deterministic coverage of shared document lock ownership and teardown."""

import asyncio
import hashlib

import pytest
from anyio import Lock
from fastapi import HTTPException

from app.sessions.pdf_storage import SessionPDFStorage


def stripe(identifier):
    return hashlib.sha256(identifier.encode()).digest()[0]


@pytest.fixture
def locks():
    storage = SessionPDFStorage.__new__(SessionPDFStorage)
    storage.locks = [Lock() for _ in range(256)]
    return storage


def identifiers():
    first = "doc_" + f"{0:032x}"
    pool = [f"doc_{index:032x}" for index in range(1, 4096)]
    collision = next(value for value in pool if stripe(value) == stripe(first))
    independent = next(value for value in pool if stripe(value) != stripe(first))
    return first, collision, independent


@pytest.mark.asyncio
async def test_colliding_stripes_reject_and_distinct_stripes_proceed(locks):
    first, collision, independent = identifiers()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def hold():
        with locks.claim_many([first]):
            entered.set()
            await release.wait()

    holder = asyncio.create_task(hold())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        with pytest.raises(HTTPException) as rejection:
            with locks.claim_many([collision]):
                pytest.fail("A second operation entered a held stripe")
        assert rejection.value.status_code == 409
        assert rejection.value.detail["code"] == "document_busy"
        with locks.claim_many([independent]):
            assert locks.locks[stripe(independent)].locked()
    finally:
        release.set()
        await holder
    with locks.claim_many([collision]):
        assert locks.locks[stripe(collision)].locked()


@pytest.mark.asyncio
async def test_cancelled_holder_releases_stripe(locks):
    first, collision, _ = identifiers()
    entered = asyncio.Event()

    async def hold():
        with locks.claim_many([first]):
            entered.set()
            await asyncio.Event().wait()

    holder = asyncio.create_task(hold())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
    finally:
        holder.cancel()
        with pytest.raises(asyncio.CancelledError):
            await holder
    with locks.claim_many([collision]):
        assert locks.locks[stripe(collision)].locked()


@pytest.mark.asyncio
async def test_exception_releases_all_claimed_stripes(locks):
    first, collision, independent = identifiers()
    with pytest.raises(ValueError, match="synthetic operation failure"):
        with locks.claim_many([first, independent]):
            raise ValueError("synthetic operation failure")
    with locks.claim_many([collision, independent]):
        assert locks.locks[stripe(collision)].locked()
        assert locks.locks[stripe(independent)].locked()
