# Session-owned dense indexing

Enable both `ANONYMOUS_PDF_ENABLED=true` and `ANONYMOUS_INDEX_ENABLED=true`
only in controlled private Linux verification. Both are off by default.
With PDF storage alone, OpenAPI has 30 paths. Enabling the explicit
`POST /api/v1/session/documents/{identifier}/index` adds one path.
The same endpoint retries and replaces an index. It requires an active owner,
trusted Origin and CSRF header. Uploads still do not start indexing automatically.

| Account ingestion dependency | Anonymous use |
|---|---|
| `DocumentService._extract` and `rag_service.read_pdf_pages` | Share the pypdf stream extractor. Anonymous files are opened through owner-scoped, no-follow descriptors. |
| `rag_service.split_documents` | Same recursive character splitter, size 1000, overlap 200, original page boundaries and zero-based page metadata. |
| `rag_service.get_embeddings` | Same CPU HuggingFace adapter and normalized MiniLM baseline. An independent anonymous instance loads only the pinned local snapshot. |
| Account Chroma singleton, Mongo document status and account collections | Stay on the account path. Anonymous Chroma lives in a separate private `vectors/` sibling of the SQLite file, distinct from both account Chroma and PDF storage. |
| Account UUID5 document/index IDs | Reuse the deterministic UUID5 construction within an owner collection. |
| R1 lifecycle, v3 repository and R2.2 operation slot | Register a session operation, share document stripes with PDF access/deletion and fence every SQLite state write. |

The pinned snapshot is `sentence-transformers/all-MiniLM-L6-v2` revision
`1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. The adapter fails closed if this
snapshot is absent. Embeddings are 384-dimensional and unit-normalized.
Chroma uses the account baseline's squared L2 configuration. Each embedding
batch has at most 32 chunks. Post-extraction guards cap extracted text at
4 million characters and an index at 4096 chunks. Those guards do not cap
parser work itself. The pinned pypdf parser rejects encrypted and malformed
inputs where parsing terminates. Empty and image-only PDFs cannot become READY.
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

One anonymous index can hold the process slot at once. Each index also holds
the existing bounded document stripe through final commit. Concurrent
operations return retryable or busy errors. Extraction, embedding and Chroma
calls run off-loop and are joined on cancellation. Live authorization is
checked around stages and before READY. Cancellation cannot forcibly stop
arbitrary native/model/parser work. Outstanding operations and retained
SQLite metadata keep cleanup obligations durable.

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
R2.5 may supply a query embedding under the same verified model contract.
There is no anonymous query or generation endpoint.

R2.4 should keep conversation and selection changes owner-scoped and must
not derive access authority from client collection names. R2.6 should use
the durable document marker and typed namespaces for terminal-claim-scoped
cleanup only after actual operation drain. This is a single-process private
Linux deployment model. SQLite does not make files and vectors atomic.
Parser process isolation, aggregate quotas, full cleanup and public
deployment gates remain pending. No visitor content or identifiers enter
permanent research storage.
