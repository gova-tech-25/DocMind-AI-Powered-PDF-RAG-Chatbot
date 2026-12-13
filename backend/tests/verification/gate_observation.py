"""Disposable verification instrumentation for anonymous SSE and document fixtures."""

import contextvars
import hashlib
import json
import re
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from app.sessions import resources
from app.sessions.pdf_storage import SessionPDFStorage


_probe = contextvars.ContextVar("gate_probe", default=None)
_document_id = contextvars.ContextVar("gate_document_id", default=None)
_records = {}
_used_stripes = set()
_candidate = 1


def stripe(identifier):
    return hashlib.sha256(identifier.encode()).digest()[0]


def seed_stripes(identifiers):
    _used_stripes.update(map(stripe, identifiers))


def _allocate():
    global _candidate
    # Enumeration is deterministic. Allocate at most one fixture per stripe.
    while _candidate < 65536:
        identifier = UUID(int=_candidate)
        _candidate += 1
        value = stripe("doc_" + identifier.hex)
        if value not in _used_stripes:
            _used_stripes.add(value)
            return identifier
    raise RuntimeError("Disposable document stripes exhausted")


def install():
    create = resources.DocumentRepository.create

    async def create_fixture(self, owner, **properties):
        token = _document_id.set(_allocate())
        try:
            return await create(self, owner, **properties)
        finally:
            _document_id.reset(token)

    def fixture_uuid():
        return _document_id.get() or uuid4()

    resources.DocumentRepository.create = create_fixture
    resources.uuid4 = fixture_uuid
    claim = SessionPDFStorage.claim_many

    @contextmanager
    def observe_claim(self, identifiers):
        row = _probe.get()
        acquired = False
        try:
            with claim(self, identifiers):
                acquired = True
                if row is not None:
                    row["claimed_stripes"].extend(sorted({stripe(i) for i in identifiers}))
                    row["acquisitions"] += 1
                yield
        finally:
            if row is not None and acquired:
                row["releases"] += 1

    SessionPDFStorage.claim_many = observe_claim


class ObserveASGI:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].endswith("/query/stream"):
            return await self.app(scope, receive, send)
        key = dict(scope["headers"]).get(b"x-diag-id", b"").decode("ascii", errors="ignore")
        if not re.fullmatch(r"[a-f0-9-]{36}", key):
            return await self.app(scope, receive, send)
        row = {
            "bytes": 0, "final_bodies": 0, "terminals": [],
            "returned": False, "claimed_stripes": [],
            "acquisitions": 0, "releases": 0,
        }
        _records[key] = row
        token = _probe.set(row)
        digest = hashlib.sha256()

        async def observe(message):
            if message["type"] == "http.response.start":
                row["status"] = message["status"]
            await send(message)
            if message["type"] == "http.response.body":
                body = message.get("body", b"")
                digest.update(body)
                row["bytes"] += len(body)
                row["terminals"].extend(
                    event.decode("ascii")
                    for event in re.findall(rb'^data: \{"type":"(complete|error|cancelled)",', body, re.M)
                )
                if not message.get("more_body", False):
                    row["final_bodies"] += 1
                    row["sha256"] = digest.hexdigest()

        try:
            await self.app(scope, receive, observe)
            row["returned"] = True
        finally:
            _probe.reset(token)


def outcome(key):
    ingress = []
    path = Path("/gate-ingress/completion.jsonl")
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                # nginx may have been in the middle of its last append.
                continue
            if row["key"] == key:
                ingress.append(row)
    return {"asgi": _records.get(key), "ingress": ingress}
