# Anonymous PDF storage and document API

R2.2 is disabled by default. Enable `ANONYMOUS_PDF_ENABLED=true` only on a
controlled local Linux deployment. Supported Windows development uses a Linux
container with a Linux filesystem volume. Enabling the feature in native
Windows fails closed because this implementation requires Linux directory
descriptors and no-follow operations. `ANONYMOUS_PDF_ROOT` can override the
private `pdfs` sibling of the configured session database. Provision the parent
on local storage outside source, static paths, account storage, synchronized
folders and research storage. The feature requires one application process
per database and PDF root. Do not share this storage with another service.

The existing account path uses R4A multipart admission, a sanitized display
name and signature validation before account staging, extraction, Beanie status
updates and indexing in the account Chroma collection. Anonymous routes reuse
R4A admission, the filename sanitizer, the R1 cookie, Origin and CSRF boundary,
the R1 operation coordinator and SQLite fence, and the v3 document repository.
Account endpoint paths and account MongoDB/PDF/vector operations are separate.

| Method and path under `/api/v1/session/documents` | Result |
|---|---|
| POST `/upload` | Multipart `file`; 201 with metadata |
| POST `/upload-multi` | Multipart repeated `files`; 200 ordered outcomes with document or validation error |
| GET base path | Metadata array with optional opaque `after` cursor and `limit` 1–100, default 25 |
| GET `/{id}` | Owner-scoped metadata, generic 404 for unknown or foreign ID |
| GET `/{id}/content` | Authorized PDF attachment with no-store, nosniff and safe encoded display name |
| DELETE `/{id}` | CSRF-protected withdrawal and verified local file absence; 204 on success including a retry on a retained tombstone |

There are five additional OpenAPI paths and six operations when enabled. The
document view exposes ID, display filename, size, state, counts and UTC
microsecond timestamps. It omits the owner, SQLite storage reference, digest
and host paths. Requests require an explicitly established session. Account
Authorization headers do not grant access. Ordinary document operations do
not renew inactivity. The existing explicit session activity endpoint is the
renewal mechanism.

Default R4A limits remain 50 MiB per PDF, 52 MiB for the single multipart body,
105 MiB for a batch, five files, five fields, 16 KiB per ordinary field, two
shared upload slots and a 120-second body receive deadline. The existing
admission layer counts actual ASGI bytes, validates framing and closes spool
files, including on disconnection or incomplete multipart. Nginx forwards
these two upload bodies without request buffering when configured as in this
repository. Other proxies can still buffer.

```mermaid
flowchart LR
    A[Session and CSRF check] --> B[Bounded multipart admission]
    B --> C[Register upload operation]
    C --> D[Fenced uploading row]
    D --> E[Exclusive part file and bounded copy]
    E --> F[Sync and publish without overwrite]
    F --> G[Fenced processing metadata commit]
    D -. interruption .-> H[Durable draft or tombstone]
    E -. interruption .-> H
    F -. interruption .-> H
    H --> I[Bounded startup reconciliation or explicit deletion]
```

The viewer filename is validated with the existing filename rules. It never
selects a path. The upload accepts the PDF extension and signature and counts
bytes, independent of the declared MIME type. It rejects an empty upload.
Multipart truncation is distinct from structural PDF corruption. R2.2 does
not parse a structurally invalid file that has a PDF signature, and a
signature is not a safety or readability guarantee. Indexing, parser
containment and aggregate per-session storage quotas are later gates.

Each path is `<private-root>/<domain-hashed-owner>/<opaque-document-id>.pdf`,
with a distinct reserved `.part` filename in that private directory. The
filesystem code walks directory descriptors without following symlinks, opens
regular private files, and publishes with an exclusive hard link, then
removes the staging name. Duplicate names get separate IDs. File copies
and reads use 256 KiB chunks. No new schema state is needed: `uploading` is
a durable unconfirmed write, `processing` is stored but not eligible for
retrieval, and `deleting` is withdrawn. Validation failures in a batch are
reported per file. Session loss or storage failure can abort the request
after earlier successful files committed; listing shows those earlier files.

The uploading row commits before owned-file creation. Before publication,
known staged data is removed on ordinary failure. After uncertain publication
or fenced completion, the metadata still identifies both possible filenames.
Startup, before serving requests, reconciles up to 100 uploading rows by
removing both names before marking the row error. Unresolved rows remain
durable. Active owners can use DELETE to retry unresolved file cleanup.
Terminal owners cannot retry through the API. R2.6 must reclaim their durable
obligations, including backlogs beyond that startup batch. There is no
filesystem/SQLite atomic commit. Native calls can delay cooperative stopping,
and a blocked native call must be joined before releasing its operation slot.

A bounded striped process-local lock coordinates copy, delivery and deletion.
Conflicting active file operations return 409 for retry. DELETE fences the
withdrawal and removes selections before attempting physical deletion.
It only returns 204 after verified absence and retains a deleting tombstone
for idempotency and future vector cleanup. Failed deletion returns 503.
R2.6 will need a terminal-claim-scoped, verified file and vector cleanup
protocol before discarding those tombstones. Existing journal guards refuse
completion while those metadata rows remain.

Content is served only through the API and only from a finalized PDF with a
matching metadata size and valid processing/ready state. Range headers are
ignored and the whole authorized file is streamed; no multipart byte ranges
are implemented. A live session checkpoint precedes delivery of each chunk.
Session loss after headers aborts the transfer and bytes already sent cannot
be recalled. The backend never creates anonymous vectors, parses PDFs or
invokes a provider. Public deployment remains blocked on storage quotas,
parser containment, full cleanup, previous release blockers and deployment
verification.
