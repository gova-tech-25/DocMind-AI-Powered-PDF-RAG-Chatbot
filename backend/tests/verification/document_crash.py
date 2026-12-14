"""Disposable subprocess for integration tests of real OS process loss."""

import asyncio
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi import HTTPException

from app import main
from app.sessions.cleanup import DocumentRecovery
from app.sessions.vector_index import DIMENSIONS, _identifiers


CRASH = 83
UNIT = [1.0] + [0.0] * (DIMENSIONS - 1)


def exit_now(*args, **kwargs):
    os._exit(CRASH)


async def run(mode, phase, location):
    root = Path(location)
    payload = (root / "fixture.pdf").read_bytes()
    metadata = root / "test-metadata.json"

    async def without_warmup(*args):
        pass

    main._warm_embeddings = without_warmup
    main.warm_prompt_templates = lambda: None
    if mode == "recovery-crash":
        DocumentRecovery._acknowledge = exit_now
    app = main.create_application()
    async with main.lifespan(app):
        storage = app.state.session_pdfs
        operations = app.state.session_operations
        index = app.state.session_index
        sessions = app.state.anonymous_sessions
        index._embed = lambda texts: [UNIT[:] for _ in texts]

        async def save(owner):
            source = BytesIO(payload)

            async def read(size):
                return source.read(size)

            async with operations.register(owner) as operation:
                return await storage.save(operation, SimpleNamespace(filename="fixture.pdf", size=len(payload), read=read))

        if mode == "crash":
            created = await sessions.create()
            from app.ownership import OwnerType, _issue_owner
            owner = _issue_owner(OwnerType.SESSION, created.session.owner_id, created.session.expires_at)
            if phase in {"upload", "publish"}:
                if phase == "upload":
                    write = storage._chunk

                    def interrupted(*args, **kwargs):
                        write(*args, **kwargs)
                        exit_now()

                    storage._chunk = interrupted
                else:
                    publish = storage._publish

                    def interrupted(row):
                        publish(row)
                        exit_now()

                    storage._publish = interrupted
                metadata.write_text(json.dumps({"owner": owner.owner_id}), encoding="utf-8")
                await save(owner)
                raise AssertionError("Upload crash hook was not reached")

            document = (await save(owner))["id"]
            chat = await app.state.session_conversations.create(owner, title="Crash verification")
            await app.state.session_selections.replace(owner, chat["id"], [document])
            metadata.write_text(json.dumps({"owner": owner.owner_id, "document": document,
                                            "chat": chat["id"]}), encoding="utf-8")
            if phase == "parse":
                original = index._parser._command
                worker_code = """
import os, pathlib, runpy, sys, time
script, marker, *args = sys.argv[1:]
run = runpy.run_path(script)["main"]
def held(*limits):
    pathlib.Path(marker).write_text(str(os.getpid()))
    time.sleep(60)
run.__globals__["_parse"] = held
os._exit(run(*map(int,args)))
"""
                marker = root / "parser.pid"

                def command(text_limit=None):
                    executable, flags, script, *arguments = original(text_limit)
                    return [executable, flags, "-c", worker_code, script, str(marker), *arguments]

                index._parser._command = command

                async def die_after_parser_started():
                    async with asyncio.timeout(8):
                        while not marker.exists() or not marker.stat().st_size:
                            await asyncio.sleep(.02)
                    exit_now()

                async with asyncio.TaskGroup() as group:
                    group.create_task(die_after_parser_started())
                    async with operations.register(owner) as operation:
                        await index.index_document(operation, document)
                raise AssertionError("Parser crash hook was not reached")
            if phase == "embed":
                index._embed = exit_now
            if phase == "index":
                from chromadb.api.models.Collection import Collection
                upsert = Collection.upsert

                def partial(collection, **fields):
                    upsert(collection, **{key: value[:1] for key, value in fields.items()})
                    exit_now()

                Collection.upsert = partial
            async with operations.register(owner) as operation:
                await index.index_document(operation, document)
            if phase == "delete":
                remove = storage._remove

                def interrupted(row, *args):
                    remove(row, *args)
                    exit_now()

                storage._remove = interrupted
                async with operations.register(owner) as operation:
                    await storage.delete(operation, document, vector_cleanup=index.delete_vectors)
            raise AssertionError("Crash hook was not reached")

        assert mode != "recovery-crash", "Recovery acknowledgement crash hook was not reached"
        recorded = json.loads(metadata.read_text(encoding="utf-8"))
        session = await sessions.lookup_active_owner(recorded["owner"])
        assert session is not None
        from app.ownership import OwnerType, _issue_owner
        owner = _issue_owner(OwnerType.SESSION, session.owner_id, session.expires_at)
        affected = await storage.documents.list_page(owner)
        assert len(affected) == 1
        row = affected[0]
        assert row["status"] == ("deleting" if phase == "delete" else "error")
        assert row["text_charge"] == row["index_units_charge"] == 0
        assert row["quota_document"] == (0 if phase in {"upload", "publish", "delete"} else 1)
        assert row["pdf_bytes_charge"] == (len(payload) if row["quota_document"] else 0)
        assert not list(storage.root.rglob("*.part"))
        assert len(list(storage.root.rglob("*.pdf"))) == row["quota_document"]
        scope = index._scope(owner)
        collection = index._collection(scope)
        assert collection is None or not collection.get(include=[])["ids"]
        if "chat" in recorded:
            async with operations.register(owner) as operation:
                try:
                    await index.probe(operation, recorded["chat"], UNIT)
                except HTTPException as exc:
                    assert exc.status_code == 404
                else:
                    raise AssertionError("Interrupted index remained eligible")
        if mode == "inspect":
            assert await app.state.session_lifecycle.sweep()
            again = await storage.documents.list_page(owner)
            assert again == affected, "Repeated recovery changed settled state"
            return

        document = row["id"] if row["quota_document"] else (await save(owner))["id"]
        async with operations.register(owner) as operation:
            result = await index.index_document(operation, document)
        assert result["status"] == "ready" and result["chunk_count"] == 2
        assert result["quota_document"] == 1 and result["pdf_bytes_charge"] == len(payload)
        assert index._collection(scope).get(include=[])["ids"]
        assert set(index._collection(scope).get(include=[])["ids"]) == set(_identifiers(document, 2))
        assert not operations.active_count
        for pool in (index.admission.index, index.admission.parser, index.admission.embedding):
            assert not pool.active and not pool._pending
        assert not index.admission.disk._reserved


if __name__ == "__main__":
    asyncio.run(run(*sys.argv[1:]))
