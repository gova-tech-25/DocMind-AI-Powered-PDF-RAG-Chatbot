# Anonymous conversations

Enable `ANONYMOUS_CONVERSATIONS_ENABLED=true` with private anonymous PDF storage
(`ANONYMOUS_PDF_ENABLED=true`). Invalid combinations fail at application creation.
Indexing is independently gated. Conversations and their selections work before
an index exists. Both conversation and PDF gates default to off.

## Dependencies and ownership

| Existing component | R2.4 use |
|---|---|
| Session boundary and authorizer | Exact Origin and transport policy, cookie-only authentication, CSRF on writes, no-store responses |
| Session HTTP admission and JSON body limit | Shared process concurrency cap and existing request-size limit |
| Temporary SQLite resource repositories | Composite owner constraints, keyset pagination, atomic selection replacement, completed-turn writes and cascades |
| Session transaction fence | Checks before and after the protected SQL callback in the same SQLite writer transaction |
| Operation coordinator and cleanup journal | Future long-running work uses the coordinator. Durable terminal cleanup remains pending while owned rows exist. |
| Anonymous PDF storage and vector index | Document deletion removes stored associations. The internal vector probe validates the selected documents before retrieval. |
| Account chat service, MongoDB chat and message models, and query APIs | Account JWT authorization, MongoDB idempotency and account pagination remain on their existing paths. |
| Account frontend chat client | Continues using the existing account APIs. |

## HTTP contract

Routes are relative to `/api/v1/session/conversations`. Obtain an active session
from the separate session creation API first. Send its browser cookie with
every request. Mutations require an allowed Origin and the session CSRF header.
IDs are server-generated `chat_` or `doc_` followed by 32 lowercase hex digits.
Timestamps are integer UTC microseconds since the Unix epoch.

| Method and path | Input | Success |
|---|---|---|
| `POST /` | Optional JSON object with `title`. Default title is `New conversation`. | 201 with conversation metadata |
| `GET /` | Optional `after` ID and `limit` | 200 with `{items, next_after}` |
| `GET /{id}` | Conversation ID | 200 with conversation metadata |
| `PATCH /{id}` | Required JSON `{title}` | 200 with updated metadata |
| `DELETE /{id}` | Conversation ID | 204 for a well-formed ID, including if absent or owned by someone else |
| `GET /{id}/messages` | Optional nonnegative integer `after` and `limit` | 200 with `{items, next_after}` |
| `GET /{id}/documents` | Conversation ID | 200 with `{document_ids}` in stored order |
| `PUT /{id}/documents` | Required JSON `{document_ids}` | 200 with the replacement `{document_ids}` |

Collection URLs omit the trailing slash. Metadata contains `id`, `title`,
`created_at`, and `updated_at`. History items contain `id`, `role`,
`content`, `citations`, and `created_at`. Public citations contain display
filename, page, optional document ID, excerpt and rank. Internal citation
identifiers, request IDs and owner IDs are excluded.

Errors include 400 for unexpected or repeated query parameters or ambiguous
credentials, 401 for a missing or terminal session, 403 for transport, CSRF or
Origin policy, 404 for inaccessible resources, 409 for the per-session
conversation cap, 413 for oversized bodies, 422 for invalid input, and 503
for admission or temporary-storage failure. Invalid body details omit submitted
values. Application errors use `{"detail":{"code":"…","message":"…"}}`.
Busy and storage responses may include `Retry-After`. A body rejected by
nginx receives its normal ingress 413 response. Enabled conversations add
four OpenAPI paths and eight operations. FastAPI's generated 422 schema
describes framework validation, while the conversation router returns the
sanitized error envelope at runtime.

Titles are trimmed, 1–255 characters long, and exclude ASCII control
characters. Writes accept only the fields listed above. The ingress permits
32 KiB for conversation requests. Other session route limits are unchanged.
The per-owner cap
defaults to 100 and is configurable from 1 to 1000 via
`ANONYMOUS_CONVERSATIONS_PER_SESSION`. Counting and creation share a writer
transaction. There is no implicit activity renewal or implicit owner creation.

## Pagination, selection and citations

Conversation pages use ascending immutable ID order (default 25, maximum
100). History pages use ascending SQLite sequence order (default 10, maximum
20), independent of clock ties. Send `next_after` unchanged to continue.
A full final page may yield one empty continuation. A page traversal is not a
snapshot across requests. Concurrent conversation creations whose opaque IDs
sort before the cursor appear on a fresh traversal. History appends remain
reachable by advancing the cursor. R2.5 can use the same owner-scoped access
boundary when implementing a bounded recent-turn context window.

A conversation may select up to 100 distinct existing documents from its own
session. Unindexed or failed documents can remain selected for future indexing.
Foreign, unknown and deleting documents are rejected. Invalid requests preserve
the previous selection. Replacement and its metadata timestamp share a
transaction. Empty selection is explicit. The existing index probe fails closed
for empty, unready, incomplete or incompatible indexes and scopes Chroma
queries to the verified selection and owner. R2.5 must revalidate at query time.

Document deletion removes the affected associations only. Historical citations
may retain the display metadata of a deleted PDF. Future citation viewers should
use the protected PDF API and show an unavailable state when the file cannot be
obtained.

## Trusted persistence, deletion and expiry

The application exposes `app.state.session_messages.save_turn` to trusted
services. It accepts a verified session owner, conversation ID, request ID,
user question, completed assistant answer and validated citations. Supported
roles are user and assistant. Each message is limited to 65,536 characters.
Citation batches are capped at 100 entries and 65,536 serialized characters.
Request IDs are bounded to 128 ASCII letters, digits, underscores or hyphens.
There is no public message-writing endpoint.

The existing schema is used without a migration. A single fenced SQLite
transaction checks the conversation, checks the scoped request ID, inserts
both messages and updates the conversation timestamp. A request with the same
owner, conversation, ID and canonical payload returns the persisted pair.
Conflicting payloads raise `ResourceConflict`. The uniqueness constraint and
the writer lock serialize concurrent retries across connections. The records
survive restart as long as their temporary database survives. Conversation
creation creates a separate conversation for each accepted POST, even when
titles match. The persisted turn contract provides no provider or SSE replay.

The resource write and active-session check are serialized by
`BEGIN IMMEDIATE`. The fence rechecks expiry after the callback, before
committing. Expiry across that boundary rolls the protected writes back.
Revocation and conversation deletion serialize against the same writer lock.
R2.5 should call this interface only for completed turns and leave the database
untouched for failed or cancelled turns that have yet to commit. Cancellation
after SQLite commits leaves the completed pair available through history.

Hard-deleting a conversation cascades to its messages, scoped request IDs and
selection associations. PDFs, vectors and other conversations remain present.
A stale writer cannot recreate a deleted conversation. After expiry or
revocation, protected reads and writes fail. Existing cleanup jobs remain
durable and cannot report success while resource rows remain. Full multi-store
physical cleanup is deferred to R2.6. SQLite provides no atomic commit across
the filesystem, ChromaDB or external providers. Parser isolation, aggregate
quotas and public deployment remain outside this phase.
