"""Internal session-owned repositories. No routes or physical storage operations."""

import json
import re
from dataclasses import dataclass
from uuid import uuid4

from app.core.citations import SourceCitation
from app.ownership import not_found
from app.services.context_budget import MAX_HISTORY_QUESTIONS, MAX_QUESTION_CHARACTERS
from app.sessions.quotas import reserve_upload
from app.sessions.repository import timestamp


class ResourceConflict(ValueError):
    """The requested state change conflicts with stored state."""


class ConversationCapacityReached(ResourceConflict):
    """The session already owns its maximum number of conversations."""


def _text(value, limit):
    if not isinstance(value, str) or not 1 <= len(value) <= limit or "\0" in value:
        raise ValueError("Invalid resource text")
    return value


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("Invalid resource identifier")
    return value


def _limit(limit):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Page size must be 1 through 100")
    return limit


def _row(db, table, key, identifier):
    row = db.execute(f"SELECT * FROM {table} WHERE owner_id=? AND id=?",
                     (key, identifier)).fetchone()
    if row is None:
        raise not_found()
    return dict(row)


class _Repository:
    def __init__(self, sessions, clock):
        self.sessions = sessions
        self.clock = clock

    async def _run(self, owner, operation, *, commit_guard=None, growing=False):
        # A single snapshot and the same terminal/expiry checks for reads and writes.
        return await self.sessions.fenced_write(
            owner, self.clock, operation, commit_guard=commit_guard, growing=growing,
        )


class _Records(_Repository):
    async def get(self, owner, identifier):
        identifier = _id(identifier)
        return await self._run(owner, lambda db, key: _row(db, self._table, key, identifier))

    async def list_page(self, owner, *, after=None, limit=25):
        cursor = "" if after is None else _id(after)
        limit = _limit(limit)
        def read(db, key):
            rows = db.execute(f"""SELECT * FROM {self._table}
                WHERE owner_id=? AND id>? ORDER BY id LIMIT ?""", (key, cursor, limit))
            return [dict(row) for row in rows]
        return await self._run(owner, read)


class DocumentRepository(_Records):
    _table = "temporary_documents"
    _transitions = {
        "uploading": {"processing", "error", "deleting"},
        "processing": {"ready", "error", "deleting"},
        "ready": {"processing", "deleting"},
        "error": {"processing", "deleting"},
        "deleting": set(),
    }

    async def create(self, owner, *, filename, file_size, identifier=None, settings=None, upload_size=None):
        _text(filename, 255)
        if any(character in filename for character in "/\\") or filename in {".", ".."}:
            raise ValueError("Use a display filename")
        if type(file_size) is not int or not 0 <= file_size < 2**63:
            raise ValueError("Invalid file size")
        identifier = _id(identifier) if identifier is not None else "doc_" + uuid4().hex

        def insert(db, key):
            now = timestamp(self.clock)
            charged, reason = ((file_size, None) if settings is None else
                               reserve_upload(db, key, settings, upload_size, minimum=5))
            db.execute("""INSERT INTO temporary_documents
                       (id,owner_id,filename,storage_ref,file_size,status,created_at,updated_at,pdf_bytes_charge)
                       VALUES (?,?,?,?,?,'uploading',?,?,?)""",
                       (identifier, key, filename, identifier, file_size, now, now, charged))
            return {**_row(db, self._table, key, identifier), "upload_quota_reason": reason}
        return await self._run(owner, insert, growing=True)

    async def transition(self, owner, identifier, status, *, page_count=0,
                         chunk_count=0, failure=None, index_version=None):
        identifier = _id(identifier)
        if any(type(count) is not int or not 0 <= count < 2**63
               for count in (page_count, chunk_count)):
            raise ValueError("Invalid document counts")
        if index_version is not None:
            _id(index_version)
        if failure not in {None, "upload", "parse", "index", "cleanup"}:
            raise ValueError("Invalid failure category")
        if status == "ready" and (not page_count or not chunk_count or failure is not None):
            raise ValueError("Ready documents require pages and chunks")

        def update(db, key):
            current = _row(db, self._table, key, identifier)
            if status not in self._transitions[current["status"]]:
                raise ResourceConflict("Invalid document transition")
            db.execute("""UPDATE temporary_documents SET status=?,page_count=?,chunk_count=?,
                          failure=?,index_version=?,updated_at=MAX(updated_at,?)
                          WHERE owner_id=? AND id=?""",
                       (status, page_count, chunk_count, failure, index_version,
                        timestamp(self.clock), key, identifier))
            return _row(db, self._table, key, identifier)
        if status == "deleting":
            raise ValueError("Use request_deletion to preserve storage metadata")
        return await self._run(owner, update)

    async def request_deletion(self, owner, identifier):
        identifier = _id(identifier)
        def update(db, key):
            _row(db, self._table, key, identifier)
            db.execute("""UPDATE temporary_documents SET status='deleting',updated_at=MAX(updated_at,?)
                          WHERE owner_id=? AND id=? AND status!='deleting'""",
                       (timestamp(self.clock), key, identifier))
            db.execute("DELETE FROM temporary_selections WHERE owner_id=? AND document_id=?",
                       (key, identifier))
            return _row(db, self._table, key, identifier)
        return await self._run(owner, update)


class ConversationRepository(_Records):
    _table = "temporary_conversations"

    async def create(self, owner, *, title, provider=None, system_prompt=None, max_conversations=None):
        _text(title, 255)
        if provider is not None:
            _id(provider)
        if system_prompt is not None:
            _text(system_prompt, 16384)
        identifier = "chat_" + uuid4().hex

        def insert(db, key):
            if max_conversations is not None and db.execute(
                "SELECT 1 FROM temporary_conversations WHERE owner_id=? LIMIT 1 OFFSET ?",
                (key, max_conversations - 1),
            ).fetchone():
                raise ConversationCapacityReached("Conversation limit reached")
            now = timestamp(self.clock)
            db.execute("INSERT INTO temporary_conversations VALUES (?,?,?,?,?,?,?)",
                       (identifier, key, title, provider, system_prompt, now, now))
            return _row(db, self._table, key, identifier)
        return await self._run(owner, insert, growing=True)

    async def rename(self, owner, identifier, title):
        _id(identifier)
        _text(title, 255)
        def update(db, key):
            db.execute("""UPDATE temporary_conversations SET title=?,updated_at=MAX(updated_at,?)
                          WHERE owner_id=? AND id=?""", (title, timestamp(self.clock), key, identifier))
            return _row(db, self._table, key, identifier)
        return await self._run(owner, update, growing=True)

    async def delete(self, owner, identifier):
        _id(identifier)
        # Missing and foreign targets have the same idempotent result.
        return await self._run(owner, lambda db, key: db.execute(
            "DELETE FROM temporary_conversations WHERE owner_id=? AND id=?", (key, identifier)
        ).rowcount > 0)


class MessageRepository(_Repository):
    @staticmethod
    def _turn_rows(db, key, conversation, request_id):
        return db.execute("""SELECT * FROM temporary_messages
            WHERE owner_id=? AND conversation_id=? AND request_id=? ORDER BY sequence""",
                          (key, conversation, request_id)).fetchall()

    async def find_turn(self, owner, conversation, request_id):
        _id(conversation)
        _id(request_id)

        def read(db, key):
            _row(db, "temporary_conversations", key, conversation)
            return self._decode(self._turn_rows(db, key, conversation, request_id))
        return await self._run(owner, read)

    async def recent_questions(self, owner, conversation):
        _id(conversation)

        def read(db, key):
            _row(db, "temporary_conversations", key, conversation)
            rows = db.execute("""SELECT CASE WHEN length(content) <= ? THEN content END FROM temporary_messages
                WHERE owner_id=? AND conversation_id=? AND role='user'
                ORDER BY sequence DESC LIMIT ?""", (MAX_QUESTION_CHARACTERS, key, conversation,
                                                     MAX_HISTORY_QUESTIONS)).fetchall()
            return [row[0] for row in reversed(rows)]
        return await self._run(owner, read)

    async def save_turn(self, owner, conversation, request_id, *, question, answer, citations=(),
                        query_state=None, selection_guard=None, commit_guard=None):
        _id(conversation)
        _id(request_id)
        _text(question, 65536)
        _text(answer, 65536)
        if not isinstance(citations, (list, tuple)) or len(citations) > 100:
            raise ValueError("Citation batch too large")
        encoded = json.dumps([SourceCitation.model_validate(c).model_dump(mode="json")
                              for c in citations], ensure_ascii=False, allow_nan=False,
                             sort_keys=True, separators=(",", ":"))
        _text(encoded, 65536)
        expected = [("user", question, "[]"), ("assistant", answer, encoded)]
        state = None if query_state is None else _text(json.dumps(
            query_state, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")), 65536)

        def insert(db, key):
            _row(db, "temporary_conversations", key, conversation)
            if selection_guard is not None:
                selection_guard(db, key)
            existing = self._turn_rows(db, key, conversation, request_id)
            if existing:
                saved = existing[-1]["query_state"]
                if state is None:
                    identical = saved is None and [(r["role"], r["content"], r["citations"])
                                                   for r in existing] == expected
                else:
                    identical = saved is not None and json.loads(saved)["request"] == query_state["request"]
                if not identical:
                    raise ResourceConflict("Request ID already bound to another turn")
                return self._decode(existing)
            now = timestamp(self.clock)
            for role, content, sources in expected:
                db.execute("""INSERT INTO temporary_messages
                    (id,owner_id,conversation_id,role,content,citations,request_id,created_at,query_state)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                           ("msg_" + uuid4().hex, key, conversation, role, content, sources, request_id,
                            now, state if role == "assistant" else None))
            db.execute("""UPDATE temporary_conversations SET updated_at=MAX(updated_at,?)
                          WHERE owner_id=? AND id=?""", (now, key, conversation))
            return self._decode(self._turn_rows(db, key, conversation, request_id))
        return await self._run(owner, insert, commit_guard=commit_guard, growing=True)

    @staticmethod
    def _decode(rows):
        messages = []
        for row in rows:
            message = dict(row)
            query = message.pop("query_state")
            if query is not None:
                message["query_state"] = json.loads(query)
            message["citations"] = json.loads(row["citations"])
            messages.append(message)
        return messages

    async def list_page(self, owner, conversation, *, after=0, limit=25):
        _id(conversation)
        if type(after) is not int or not 0 <= after < 2**63:
            raise ValueError("Invalid message cursor")
        _limit(limit)
        def read(db, key):
            _row(db, "temporary_conversations", key, conversation)
            return self._decode(db.execute("""SELECT * FROM temporary_messages
                WHERE owner_id=? AND conversation_id=? AND sequence>?
                ORDER BY sequence LIMIT ?""", (key, conversation, after, limit)))
        return await self._run(owner, read)

    async def recent_page(self, owner, conversation, *, before=None, limit=20):
        _id(conversation)
        _limit(limit)
        cursor = 2**63 - 1 if before is None else before

        def read(db, key):
            _row(db, "temporary_conversations", key, conversation)
            rows = db.execute("""SELECT * FROM temporary_messages
                WHERE owner_id=? AND conversation_id=? AND sequence<?
                ORDER BY sequence DESC LIMIT ?""", (key, conversation, cursor, limit)).fetchall()
            return self._decode(reversed(rows))
        return await self._run(owner, read)


@dataclass(frozen=True)
class SelectedDocument:
    id: str
    filename: str
    status: str
    index_version: str | None
    updated_at: int
    page_count: int
    chunk_count: int


class SelectionRepository(_Repository):
    @staticmethod
    def read_snapshot(db, key, conversation):
        _row(db, "temporary_conversations", key, conversation)
        rows = db.execute("""SELECT d.id,d.filename,d.status,d.index_version,d.updated_at,d.page_count,d.chunk_count
            FROM temporary_selections s JOIN temporary_documents d
            ON d.owner_id=s.owner_id AND d.id=s.document_id
            WHERE s.owner_id=? AND s.conversation_id=? ORDER BY s.position""", (key, conversation))
        return tuple(SelectedDocument(*row) for row in rows)

    async def snapshot(self, owner, conversation):
        _id(conversation)
        return await self._run(owner, lambda db, key: self.read_snapshot(db, key, conversation))

    async def replace(self, owner, conversation, documents):
        _id(conversation)
        if not isinstance(documents, (list, tuple)) or len(documents) > 100:
            raise ValueError("Select at most 100 documents")
        identifiers = tuple(_id(value) for value in documents)
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Duplicate selected document")

        def update(db, key):
            _row(db, "temporary_conversations", key, conversation)
            for identifier in identifiers:
                if _row(db, "temporary_documents", key, identifier)["status"] == "deleting":
                    raise not_found()
            db.execute("DELETE FROM temporary_selections WHERE owner_id=? AND conversation_id=?",
                       (key, conversation))
            db.executemany("INSERT INTO temporary_selections VALUES (?,?,?,?)",
                           ((key, conversation, identifier, i) for i, identifier in enumerate(identifiers)))
            db.execute("""UPDATE temporary_conversations SET updated_at=MAX(updated_at,?)
                          WHERE owner_id=? AND id=?""", (timestamp(self.clock), key, conversation))
            return identifiers
        return await self._run(owner, update, growing=bool(identifiers))

    async def get(self, owner, conversation, *, for_retrieval=False):
        _id(conversation)
        def read(db, key):
            _row(db, "temporary_conversations", key, conversation)
            rows = db.execute("""SELECT s.document_id,d.status FROM temporary_selections s
                JOIN temporary_documents d ON d.owner_id=s.owner_id AND d.id=s.document_id
                WHERE s.owner_id=? AND s.conversation_id=? ORDER BY s.position""",
                              (key, conversation)).fetchall()
            if for_retrieval and (not rows or any(row["status"] != "ready" for row in rows)):
                raise not_found()
            return tuple(row["document_id"] for row in rows)
        return await self._run(owner, read)
