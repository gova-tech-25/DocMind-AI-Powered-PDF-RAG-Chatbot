# Anonymous session cleanup and recovery

The existing session registry denies access at the inactivity deadline or
when Clear Session revokes the cookie. The default inactivity interval is
one hour. Only explicit activity renews it. The revocation response and cookie
clearing acknowledge termination and durable scheduling. Physical cleanup
runs asynchronously.

## Dependencies and resource inventory

| Resource | Location and ownership | Cleanup and verification |
|---|---|---|
| Session registry, digest, timestamps | Private SQLite database. Random, server-issued anonymous owner ID. | Expiry or revocation and the durable job share a transaction. The terminal registry row and digest remain until completed metadata is purged. |
| Active uploads, copies, indexing, extraction, retrieval, generation and SSE | Existing operation coordinator, scoped to verified owner ID. | Signal cancellation and wait for actual exit before external cleanup. A blocked worker keeps its registration. |
| Uploaded PDFs and upload drafts | Exact owner directory below private anonymous PDF root. The directory uses the trusted owner hash. Producer names are internal document IDs with `.pdf` or `.part` suffixes. | Delete eligible entries and remove the empty owner directory using descriptor-relative Linux operations. Verify the directory is absent. |
| Document and index state | Private SQLite document row, with owner ID, canonical storage reference, status, index fingerprint and counts. | Retain until external absence is verified. Remove with the final journal transaction. |
| Chroma collections, vectors and collection metadata | Separate private Chroma sibling of the session SQLite database. Name derived from the terminal identity with the existing anonymous document namespace. | Check exact collection identity and metadata, delete using Chroma, and verify by lookup. Partial, failed and obsolete vectors in the owned collection are removed together. |
| Conversations, messages, citations, selected documents, completed-turn replay | Composite owner-scoped SQLite rows. Citation and idempotency data live in the message rows. | Owner-scoped row deletion with foreign-key cascades. Verify every resource table is empty for that owner. |
| Extracted passages and generation intermediates | Process memory or the owned Chroma collection. Upload spools are owned by multipart admission. | Existing operation and multipart teardown release handles. Terminal collection cleanup removes stored indexed passages. There is no separate persistent extraction directory. |
| Cleanup claim, attempts and outcome | Existing SQLite cleanup journal. | Retry or recover the lease until verified absence. Purge terminal metadata and completed jobs together after the configured retention. |

## Order, retry and restart

The registry moves from active to expired or revoked. The existing SQL
trigger creates a pending job. The lifecycle claims it, drains operations,
deletes PDFs and the private vector collection, and checks both stores again.
The final SQLite transaction validates the terminal owner and claim token,
deletes resource rows, verifies their absence, then marks the job and registry
complete. A SQL error rolls back content deletion and completion together.
External failures preserve the database recovery records. A restart after
external deletion can confirm absence and retry the final transaction.

The worker runs one sweep at a time with up to 25 claims per sweep by default.
The default sweep interval is 60 seconds. Operation drain defaults to two
seconds, and each adapter call defaults to five seconds. A timed-out adapter
remains tracked until actual termination. Later sweeps defer while it is
outstanding. Default backoff starts at five seconds and doubles to one hour.
There is no discard threshold. Expired leases become durable retry jobs and
can be reclaimed after recovery backoff. All these intervals use the existing
anonymous lifecycle settings. Diagnostics report aggregate counts and sanitized
failure categories. The verified deployment uses one application process.

The existing 24-hour default completed-metadata retention is configurable.
Retention starts at terminal eligibility. The registry and job remain until
cleanup succeeds and the retention cutoff is satisfied. An old credential
cannot authenticate while the tombstone exists or after its purge. A new
session receives a new random owner ID. Older outcomes that never verified
both external stores are reopened in bounded batches before they can be purged.

Startup audits bounded samples of filesystem and vector namespaces and
inspects up to 100 recoverable active document rows before serving. It removes
files from interrupted uploads, cleans partial index records for interrupted
indexing, and resumes pending document deletion while retaining its deleting
tombstone. A READY row with a confirmed missing file becomes a deleting
tombstone and its selections are removed. Its vector state remains a durable
obligation for later document or session cleanup. Startup leaves inaccessible
storage, unresolved rows and work beyond its batch limit available for a
subsequent restart or normal document lifecycle retry. Terminal session jobs
continue through the normal recurring worker.

Files with canonical producer names inside an exact trusted owner directory
are recoverable even without document rows. Cleanup accepts private regular
files owned by the application user and the exact two-name hard-link pair
that interrupted publication can produce. It never follows links, scans
subdirectories or recursively deletes a storage root. A file with ambiguous
provenance, an unsafe link, or an unrecognized owner directory or collection is
left in place and requires operator review. Unknown entries under a terminal
owner directory prevent its cleanup from completing. The startup audit reports
aggregate unmatched counts and a limit indicator, never paths, owner IDs or
visitor content. Storage feature flags control access. Disabling indexing
does not turn existing collections into confirmed absence.

## Privacy and deployment

Keep the configured private roots stable across restarts and separate from
account uploads, account Chroma and shared model caches. Anonymous SQLite,
WAL, shared memory, private PDF and vector volumes, multipart staging and
visitor data are excluded from intended research backups. The application
does not control external snapshots or operator backup policies. Cleanup logs
contain no content, digests or credentials.

SQLite deletion is logical and Chroma collection deletion uses its public API.
Filesystem unlink removes names. Underlying bytes may survive in SQLite
pages, WAL, Chroma files, filesystem remnants or snapshots. Chroma deletion
may leave on-disk size unchanged. There is no cross-storage atomicity or
forensic erasure guarantee. Blocking work cooperates with cancellation and
can outlast a deadline. Parser isolation, aggregate quotas and public
deployment remain outside this phase. No public API or OpenAPI path was added.
