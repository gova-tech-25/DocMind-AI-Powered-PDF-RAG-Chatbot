# Temporary resource storage

The account dependency chain runs from document and chat APIs through Beanie
DocumentMeta, ChatSession and Message to MongoDB. Query persistence uses
chat_service.save_turn and embedded SourceCitation metadata. Account document
selection is stored on ChatSession, while account vectors use
database.get_user_collection_name. These paths remain separate.

The temporary schema retains display names, sizes, states and counts, and
replaces account IDs, ObjectIds and physical paths with session ownership and
opaque IDs. Index compatibility uses an optional version marker. Raw parser
errors are omitted. Conversations retain title, provider and system prompt.
Ordered message rows retain citations; token usage and model accounting are
deferred. Selections move to ordered associations. SQLite is colocated with R1
sessions, at the configured ANONYMOUS_SESSION_DB_PATH, with the same single
application process assumption and private directory requirements.

| Existing dependency | Temporary counterpart |
|---|---|
| Document service and DocumentMeta | DocumentRepository creates metadata and performs legal state transitions |
| Chat API and ChatSession | ConversationRepository creates, retrieves, renames and deletes scoped conversations |
| Query persistence and embedded sources | MessageRepository.save_turn persists the user and assistant rows plus conversation update atomically |
| Conversation document IDs | SelectionRepository.replace stores ordered associations; get(for_retrieval=True) validates the stored selection |
| R1 owner context and write fence | Every repository operation takes the trusted context and uses SessionRepository.fenced_write |
| R1 cleanup journal | Completion checks that temporary documents and conversations are absent inside the claim transaction |

```mermaid
erDiagram
    ANONYMOUS_SESSIONS ||--o{ TEMPORARY_DOCUMENTS : owns
    ANONYMOUS_SESSIONS ||--o{ TEMPORARY_CONVERSATIONS : owns
    TEMPORARY_CONVERSATIONS ||--o{ TEMPORARY_MESSAGES : contains
    TEMPORARY_CONVERSATIONS ||--o{ TEMPORARY_SELECTIONS : selects
    TEMPORARY_DOCUMENTS ||--o{ TEMPORARY_SELECTIONS : referenced
```

The exact DDL and indexes are in backend/app/sessions/resource_schema.py.
Initialization migrates version 2 to 3 within the existing write transaction,
also when opening a fresh database or version 1. Each connection enables and
checks foreign keys. Composite foreign keys enforce parent ownership, and
conversation deletion cascades to its messages and selections. A document's
unique opaque storage reference is generated independently of its display name.
Deleting it means marking it deleting and dropping its selection associations.
Its metadata and index version remain until future verified physical cleanup.

Document transitions allow uploading to processing or error, processing to
ready or error, and ready or error back to processing. Each live state can
enter deleting. A ready transition requires positive page and chunk counts.
Listing uses opaque ID cursors, with at most 100 rows per page. Message
pagination uses a persisted sequence. Matching request IDs replay only an
identical turn within the same conversation; mismatched content or citations
conflict. Both messages and the conversation update commit together.

Replacing selections validates every target before changing any row. Duplicates
and foreign, unknown or deleting targets are rejected. Empty explicitly clears
the selection. Non-ready documents may be selected for later use, but retrieval
denies a wholly empty selection or one containing a non-ready document.
Subsequent operations must revalidate through R1 before using these IDs.

Repository callbacks use parameterized values within BEGIN IMMEDIATE, off the
event loop. The final active-state check occurs before commit, and rollback
removes mutations that cross expiry. Competing revocation and resource writes
serialize on SQLite's writer lock. Reads also use the fence and take the writer
lock, which simplifies validity checks at the cost of read/write contention.
No such atomicity is provided for filesystem or vector operations.

Temporary rows block journal completion and eventual session purge. The
coordinator retries unresolved metadata rather than declaring an empty store.
R2.6 needs a terminal-claim-scoped adapter that removes metadata only after
resource absence is verified. R2.2 should use opaque storage references under
trusted session paths and preserve deletion metadata until cleanup. The bounded
message and page sizes are not per-session storage quotas; those remain R4B work.
SQLite/WAL deletion is not forensic erasure and Windows storage requires
appropriate OS ACLs.
