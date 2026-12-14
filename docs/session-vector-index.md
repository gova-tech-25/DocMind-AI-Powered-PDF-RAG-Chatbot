# Session-owned dense indexing

Enable both `ANONYMOUS_PDF_ENABLED=true` and `ANONYMOUS_INDEX_ENABLED=true`
only in controlled private Linux verification. Both are off by default.
With PDF storage enabled, the current OpenAPI profile has 10 paths. Enabling the explicit
`POST /api/v1/session/documents/{identifier}/index` adds one path.
The same endpoint retries and replaces an index. It requires an active owner,
trusted Origin and CSRF header. Uploads still do not start indexing automatically.

| Earlier ingestion dependency | Current anonymous use |
|---|---|
| `rag_service.read_pdf_pages` | Shares the isolated pypdf worker with anonymous indexing. Anonymous files are opened through owner-scoped, no-follow descriptors. |
| `rag_service.split_documents` | Same recursive character splitter, size 1000, overlap 200, original page boundaries and zero-based page metadata. |
| `rag_service.get_embeddings` | Same CPU HuggingFace adapter and normalized MiniLM baseline. An independent anonymous instance loads only the pinned local snapshot. |
| Account Chroma singleton, Mongo document status and account collections | Stay on the account path. Anonymous Chroma lives in a separate private `vectors/` sibling of the SQLite file, distinct from both account Chroma and PDF storage. |
| Account UUID5 document/index IDs | Reuse the deterministic UUID5 construction within an owner collection. |
| R1 lifecycle, v3 repository and R2.2 operation slot | Register a session operation, share document stripes with PDF access/deletion and fence every SQLite state write. |

The pinned snapshot is `sentence-transformers/all-MiniLM-L6-v2` revision
`1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. The adapter fails closed if this
snapshot is absent. Embeddings are 384-dimensional and unit-normalized.
Chroma uses the account baseline's squared L2 configuration. Each embedding
batch has at most 32 chunks. Configurable page-count, per-page text,
total text and chunk limits apply before embedding. The parser also has
independent CPU, memory, input, output and wall-clock limits. The pinned
pypdf parser rejects encrypted and malformed inputs. Empty and image-only PDFs cannot become READY.
Nonempty pages in mixed PDFs retain their original positions.

```mermaid
flowchart LR
    PDF[Stored PDF] --> A[Owner and operation checks]
    A --> B[Fenced processing row and index obligation]
    B --> C[Descriptor-based extraction and page splitting]
    C --> D[Replace owned document vectors in bounded batches]
    D --> E[Verify IDs, count, metadata, text and vectors]
    E --> F[Fenced READY commit]
    B -. interruption .-> G[Durable processing or error obligation]
    D -. interruption .-> G
    G --> A
```

`processing` with no index version is stored/unindexed. A fenced update
sets the index fingerprint before indexing and leaves the state
`processing`. A held operation/slot represents a live index. After an
interruption, the same row represents retryable unconfirmed work. A
recoverable stage failure records the existing `error` state. No schema
migration is required. Page/chunk counts are published with READY only after
verification. Deletion retains the tombstone and index version.

The collection name derives from the R1 typed owner namespace. The adapter
checks Chroma collection ownership metadata and distance configuration on
every lookup. Only Chroma's typed missing-collection error is interpreted as
absence. The document-associated chunks record owner namespace, document ID,
fingerprint, page and ordinal. The fingerprint is a deterministic hash of the
schema, embedding model/revision/dimension/normalization, splitter baseline,
page convention and distance metric. Chunk IDs are deterministic per document
and ordinal. Verification requests at most expected count plus one IDs for
that document, then checks actual persisted vectors and text/metadata in
bounded batches. An incompatible index, missing IDs, stale IDs or invalid
vectors blocks eligibility.

The default allows one index globally and one per session. Each index also holds
the existing bounded document stripe through final commit. Concurrent
operations return retryable or busy errors. Extraction uses a one-shot Linux
worker with bounded input, output, CPU, memory and duration. Cancellation
terminates the worker and waits for it to exit before releasing the slot.
Embedding and Chroma calls still run off-loop and may outlast a cancellation
request. Live authorization is checked around stages and before READY.
Outstanding operations and retained SQLite metadata keep cleanup
obligations durable. The existing splitter runs one bounded page at a time.
Chunk-limit rejection precedes embedding and vector writes. If a rejected
retry has old vectors, the index removes them by owner and document while
keeping the SQLite row ineligible. Indexing first reserves the session's
available text and chunk/vector quota in SQLite. Reprocessing reserves only
one replacement charge, and keeps the prior charge until its vectors are
verified absent. See [PDF extraction limits](runtime-configuration.md#pdf-extraction-limits)
and [per-session quotas](runtime-configuration.md#per-session-resource-quotas).

Before starting or retrying, SQLite records the trusted document and expected
fingerprint, so even an interrupted collection creation is discoverable.
Retry removes prior vectors matching the same owner namespace and document,
verifies absence, then rebuilds. A metadata write failure after upsert leaves
recoverable processing metadata, not usable partial results. Restart does
not automatically rerun extraction. The active owner can request retry
against the same persisted roots. If a session terminates, the full cleanup
coordinator in R2.6 must reclaim its pending obligation. A fenced transition
withdraws a document and its selections before PDF and vector deletion.
The vector delete uses both owner namespace and document ID and verifies
absence before success. Errors leave a durable deleting record. Indexing
cannot resurrect a deleting record.

Internal `probe` takes a registered session operation, a confirmed nonempty
conversation selection, an existing normalized query vector and a bounded
result count. It verifies each selected READY index under its document stripe,
queries with owner namespace, fingerprint and selected document filters,
and rechecks the selection and current authorization before returning.
The opt-in anonymous query route supplies a query embedding under the same
verified model contract.

Conversation and selection changes use server-resolved owner identities.
Terminal cleanup uses the durable document marker and typed owner namespace
after active operations drain. Private Linux storage and a single application
process are required. The recovery sweep reconciles interrupted writes and
releases charges after verified cleanup. Power-loss durability and atomic
commits across SQLite, PDF storage and Chroma remain unverified. This path
stores temporary retrieval data only. Public deployment remains gated.
