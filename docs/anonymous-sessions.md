# Anonymous-session foundation (R1.1)

This private lifecycle/storage infrastructure runs alongside the account system.
The R1.2 [cookie API](anonymous-session-api.md) now exposes this lifecycle. Existing
JWT/MongoDB/Beanie ownership, Redis diagnostics, upload admission, REST/SSE/WS, PDF
processing, Chroma and MiniLM are unchanged. Trusted code can access
`app.state.anonymous_sessions` after startup; existing account-resource endpoints do not consume it.

## Credentials and owners

`create()` returns immutable metadata and one raw credential to its trusted caller
for cookie issuance. The raw value is excluded from repr. Callers must not
log it, put it in URLs or include it in research metrics/telemetry. The separate API
contract defines browser delivery, cookie attributes and CSRF protection; production frontend integration is not
complete. Visitors cannot choose credentials, and invalid lookup never creates a
session, avoiding create-on-invalid and chosen-credential fixation behavior.

`secrets.token_urlsafe(32)` supplies 256 cryptographically random bits, encoded as
43 URL-safe characters. Canonical encoding is validated before lookup. Only
SHA-256 of a domain-separated credential string enters storage. A fast digest is
appropriate for uniformly random 256-bit credentials, unlike human passwords;
no password KDF/signing key is required. Independent `anon_` + UUID4 hex owner IDs
are not bearer credentials. Unique ID/digest constraints prevent overwrite;
creation retries fresh identifiers at most three times on uniqueness collisions.

## Storage and defaults

| Setting | Default |
|---|---|
| `ANONYMOUS_SESSION_DB_PATH` | Windows `%LOCALAPPDATA%/DocMind/temporary/sessions.sqlite3` (fallback `~/AppData/Local/...`); other OS `$XDG_STATE_HOME/DocMind/temporary/sessions.sqlite3` or `~/.local/state/DocMind/temporary/sessions.sqlite3` |
| `ANONYMOUS_SESSION_INACTIVITY_SECONDS` | 3600; integer 1–31,536,000 |
| `ANONYMOUS_SESSION_BUSY_TIMEOUT_MS` | 250; integer 1–5000 |

Configured paths must be absolute and outside the source package, tests, checkout
and recognizable OneDrive paths. Keep the dedicated directory off network shares,
other sync services, research storage and backups. Validation cannot recognize
every synchronization client or enforce backup exclusions. On Windows rely on
private LocalAppData ACLs; Python POSIX mode bits do not enforce Windows ACLs.
On POSIX the repository creates the parent 0700/database 0600 and rejects
group/other permission bits, rather than changing an existing directory's rights.
Direct database/parent symlinks are rejected. Hostile users controlling ancestor
directories are outside this guarantee. Protect WAL/SHM files and backups too.

Docker explicitly uses `/app/temporary-sessions/sessions.sqlite3`, an app-user-owned
0700 directory and separate `backend_temporary_sessions` named volume. It survives
container replacement until explicitly removed; temporary means lifecycle-scoped,
not deletion at shutdown. CI uses runner-temp storage; pytest application fixtures
use an isolated temporary location. Existing account/model caches are not migrated.

## Schema

Schema version `PRAGMA user_version=1`; UTC times are INTEGER epoch microseconds.
Immutable models expose timezone-aware UTC datetimes.

| Column | Constraint / meaning |
|---|---|
| owner_id | Non-null TEXT primary key, 37 characters |
| credential_digest | Unique non-null 32-byte BLOB |
| created_at | Non-null, nonnegative UTC timestamp |
| last_activity_at | Non-null, >= creation |
| expires_at | Non-null, > last activity |
| expired_at | Nullable irreversible expiration marker, equals expires_at when set |
| revoked_at | Nullable explicit revocation timestamp |
| cleanup_state | `not_ready`, `pending`, `complete` |
| cleanup_eligible_at | Nullable for active rows, required for terminal rows |

CHECK constraints tie active rows to `not_ready`/no eligibility, terminal rows to
pending/complete with eligibility. Partial indexes cover active expiration
`(expires_at, owner_id)` and pending cleanup `(cleanup_eligible_at, owner_id)`.
Unknown schema versions fail startup; no destructive migration is attempted.
There are no personal, IP, user-agent, PDF, conversation or research-metric fields.
`complete` is reserved for future cleanup confirmation; R1.1 exposes no operation
that claims cross-storage cleanup has succeeded.

## Lifecycle

- `create`: initial deadline = creation + inactivity timeout.
- `lookup_active`: active snapshot or None, without extending last activity or
  expiration. It may materialize an irreversible expiration marker.
- `renew_for_activity`: explicit future accepted-interaction integration only.
  No existing health/status/polling/dashboard/invalid request invokes renewal.
- Boundary is exactly `now >= expires_at`. Expiration is checked inside the
  transaction before renewal. Observed expiration becomes durable and cannot be
  reversed by later requests or clock rollback. Unobserved wall-clock rollback is
  not a monotonic-time guarantee; maintain deployment UTC clocks correctly.
- Renewal conditionally updates only unexpired/unrevoked rows. MAX preserves
  monotonic last activity/deadlines across reordered calls or clock rollback.
- `revoke`: idempotent, preserves its first timestamp, terminal. Revocation takes
  precedence over expiration in returned status. Neither state can renew.
- `expired_sessions` / `cleanup_candidates`: materialize expiration and return
  pending work in bounded batches (default 100, max 1000). No deletion occurs.
  Overdue rows outside the batch still fail lookup/renewal checks.

A returned session is a snapshot, not a reusable authorization grant. Future
integrations must revalidate at appropriate write/commit boundaries. R1.1 grants
no anonymous access to existing account resources.

## Atomicity and availability

Standard-library SQLite handles storage separately from service credential and
lifecycle rules. All database/filesystem work runs with `asyncio.to_thread`.
Each repository has an async gate and uses one short connection/transaction per
operation, plus an idle lifecycle connection keeping WAL membership stable to
avoid last-connection checkpoint/deletion races with other openers. Connections
can be closed by another worker thread but are accessed only under their gate.
`BEGIN IMMEDIATE` acquires the write lock before sampling the clock;
renewal that waits past expiration cannot revive the session. WAL allows external
readers alongside writes, but there is still one SQLite writer. FULL synchronous
mode, parameterized SQL, rollback and a bounded busy timeout are explicit.
No ORM or dependency was added; no distributed/multi-host guarantee is claimed.

Concurrent renewal/revocation serialize. Renewal first may succeed before a later
revocation; revocation first prevents renewal, and final state is terminal. Busy
and availability errors fail closed with static text, not SQL/path or credentials;
no implicit replacement session is issued. The async gate itself can queue local
callers; future public integration still needs admission/quotas. Busy timeout does
not bound filesystem hangs or disk I/O execution time.

Operation connections close after use; the idle WAL anchor closes on shutdown.
Cancellation waits for an in-flight
worker to complete before releasing its gate; mutation outcomes can be uncertain
to the cancelled caller. Shutdown drains local workers and rejects later calls
until reinitialization. Unusable storage prevents startup, and startup failure in
another component also closes session resources. No credential logging occurs.

## Future cleanup contract

A later worker must deny/revoke access, stop/drain writers with a cross-storage
commit fence, delete owner-scoped temporary PDFs, vector data and conversations,
verify deletion, then mark completion. Failures must preserve pending retryable
metadata and owner IDs. Multi-worker integration needs claims/leases/idempotency;
only a later retention policy may delete completed records. No cleanup worker,
physical visitor-data deletion, session quotas or parser isolation is implemented.
