# Session termination and cleanup coordination (R1.4)

## Existing findings and boundaries (recorded before implementation)

`backend/app/sessions/repository.py` uses off-thread SQLite WAL/FULL transactions,
BEGIN IMMEDIATE, bounded busy timeout, a per-instance async gate, and cancellation
that joins an already-started database operation. Expiration/renewal/revocation
serialize in SQLite. Terminal transitions already set cleanup eligibility in the
same transaction. Existing session metadata must remain; repeated revocation
currently resets pending and must preserve a subsequently completed cleanup.
No durable claim/retry journal, automatic monitor or operation registry exists.

`sessions/service.py` validates credentials and active state without renewal.
`sessions/authorization.py` reuses HTTP/cookie/CSRF rules and supplies live owner
revalidation; `ownership.py` requires live pre/post resource checks. Those checks
are snapshots, not cross-storage transactions. An unrelated subsequent write can
race revocation. Pure namespace helpers are not an authorization fence.

`main.py:lifespan` opens the session repository, Mongo and embedding warm-up and
closes them at shutdown. There is no anonymous background worker. Legacy account
SSE uses disconnect cancellation/task groups and shielded finite persistence;
WebSocket uses separate authorization/control/generation tasks with joining.
Document processing/deletion uses per-document claims, shielded cleanup and
off-thread extraction/index/filesystem calls. Cancelling an await does not prove
that a native/thread/provider write has stopped. Keep those account paths intact.

Legacy PDF paths, Mongo documents/conversations and account Chroma collections
remain account-owned. No real anonymous resource stores exist. R1.4 introduces
interfaces and synthetic fixtures only; actual resource integration/fencing is R2,
and parser process isolation is R4B. No destructive account handler is registered.

## Intended coordination and supported deployment

Use one application process per temporary SQLite database. Durable journal claims
serialize across repository instances, but operation cancellation/draining is
process-local: this is not distributed cancellation or verified multi-worker
resource deletion. No public administration endpoint or permanent metrics store.

Keep the original session table/columns and its coarse cleanup summary. Schema v2
adds a journal with one row per terminal owner, pending/claimed/retry/complete,
attempts, retry time, bounded failure category, lease token/deadline and outcome.
An SQLite trigger inserts eligibility on terminal transitions atomically; migration
backfills existing obligations. Claims and completion/retry use owner+token+live
lease conditions. Recovery only reclaims expired leases, never a live claim.

Authorization checks reject at the exact deadline independently of sweeps. A
configurable 60-second monitor schedules bounded batches, without overlap. Local
revocation signals registered operations immediately after durable commit. Active
operation polling bounds detection of time expiry or other-instance termination;
there is no promise that cooperative cancellation occurs at an exact wall time.

Cleanup order: confirm terminal state, deny new registration, signal cancellation,
bounded drain, invoke configured owner-scoped handlers, verify resource absence,
then conditional durable completion. A failed drain/handler/verification/lease
check leaves an obligation and bounded durable retry. A timed-out handler remains
tracked locally until it really finishes; no overlapping retry while it runs.

An empty explicitly configured resource inventory records `no_stores`, not a claim
that future PDFs or Chroma collections have been deleted. R2 must register every
real store and implement idempotent owner-scoped cleanup/absence verification.

Operations must hold registration for the entire lifetime of their writers,
including spawned children/native work; a cancellation signal is not proof of
termination. Uncooperative registered operations prevent cleanup completion and
produce retries. Before work/delivery use live revalidation; for SQLite mutations
use the supplied synchronous transactional fence with owner-scoped SQL. Do not
renew inactivity from either fence. Filesystem/Chroma need cancellation, actual
writer draining, safe owner paths and final absence checks in R2; a separate check
followed by an unrelated write is not atomic. External/native writes that outlive
their registration or process remain outside the verified contract.

## Implemented transitions and transaction boundaries

```mermaid
stateDiagram-v2
    [*] --> Active
    Active --> Expired: deadline materialized
    Active --> Revoked: explicit revoke
    Expired --> Revoked: idempotent explicit revoke
    state Cleanup {
        Pending --> Claimed: atomic owner + lease token
        Claimed --> Retry: drain / handler / verification failure
        Claimed --> Retry: expired lease recovery
        Retry --> Claimed: retry deadline reached
        Claimed --> Complete: all handlers then all absence checks
    }
    Expired --> Pending: same SQLite transaction
    Revoked --> Pending: same SQLite transaction, one job per owner
    Complete --> [*]: bounded metadata retention
```

There is no terminal-to-active transition. `anonymous_sessions.cleanup_state`
remains its original not_ready/pending/complete summary; journal pending/claimed/
retry all map to pending. Repeat revoke preserves complete instead of requeuing.
SQLite schema user_version migrates 1 to 2 atomically, retaining all nine session
columns, adding `session_cleanup_jobs`, a due index and terminal-eligibility
trigger. The journal contains owner ID, state, eligibility, attempts, retry time,
sanitized failure, claim token/deadline and explicit outcome. No bearer/digest or
content is copied. Existing terminal rows are backfilled; unknown versions fail
closed. Metadata and its digest are removed only for confirmed completed terminal
sessions older than the configured retention, in bounded owner-scoped transactions.
No unresolved obligation is purged or abandoned after an attempt threshold.

Each transaction uses BEGIN IMMEDIATE, off-thread, FULL/WAL and existing bounded
busy handling. Cleanup lease claims are atomic. Completion/retry validates current
owner+token+unexpired lease+terminal state. Recovery does not steal live claims;
after a crash a fresh lease must first expire. Attempts saturate at a bounded
integer; exponential retry delay caps, but attempts continue indefinitely.

`SessionRepository.fenced_write` accepts only a server-verified session context
and finite synchronous SQLite adapter. The adapter MUST scope SQL by its supplied
owner ID and may not touch session rows or perform external effects. The initial
active check, mutation, final active/deadline check and commit share one write
transaction. A savepoint rolls back resource writes crossing the expiry deadline
while materializing terminal cleanup eligibility outside that savepoint. A callback
failure rolls back everything. Other-connection revocation is ordered before or
after the entire transaction. Authorization is sampled immediately before commit;
this is not a wall-clock/OS scheduling guarantee for the instant after that final
sample, nor an atomic fence for unrelated stores. Delivery requires a new checkpoint.

Handlers run in explicit configured order, then ALL required stores are verified
absent. This catches resources recreated by a later handler. Handler timeout uses
bounded waits without indefinitely joining cancellation-resistant handlers; such
tasks remain tracked and block overlapping retries/completion. Callbacks must be
async, avoid blocking the event loop, and keep registration alive for actual work.
A blocked event loop, arbitrary native call, thread or remote request cannot be
forcibly stopped by this foundation. No such claim is made.

## Configuration and diagnostics

| Setting (ANONYMOUS_SESSION_ prefix) | Default | Meaning |
|---|---:|---|
| INACTIVITY_SECONDS | 3600 | Existing authorization deadline, unchanged |
| SWEEP_SECONDS | 60 | Cleanup discovery/recovery interval, independent of validity |
| CLEANUP_BATCH | 25 | Bounded discovery, recovery, claims and purge per sweep |
| DRAIN_SECONDS | 2 | Cooperative operation draining deadline |
| HANDLER_SECONDS | 5 | Each cleanup/verify callback deadline |
| RETRY_SECONDS | 5 | Initial retry/recovery backoff |
| RETRY_MAX_SECONDS | 3600 | Maximum exponential retry delay |
| OPERATION_LIMIT | 128 | Global registry limit; eight per owner |
| OPERATION_POLL_SECONDS | 1 | Active-operation validation poll; idle registry sleeps |
| COMPLETED_RETENTION_SECONDS | 86400 | Retain confirmed-completed metadata until terminal eligibility age reaches one day |

Cleanup concurrency is one per process. Lease length is derived from the bounded
drain plus all handler/verification deadlines and margin, with a 30-second minimum.
Fixed backoff has no jitter: the supported deployment has one bounded worker.
Distributed deployments need explicit fencing/cancellation and jitter design first.
Sixty seconds is an initial scheduling interval, not a measured service-level
guarantee; in backlog, bounded batches can extend scheduling latency. Authorization
still denies immediately, and active operation polling is separate.

Internal snapshots expose only bounded counters and aggregate journal counts,
pending attempt counts and oldest pending eligibility age. Sweep/shutdown logs
contain counts, not owner IDs, credentials, resource names, content or exception
payloads. There is no public diagnostic route or permanent metrics database.
Retention is not forensic erasure from WAL, snapshots, backups or storage media.
