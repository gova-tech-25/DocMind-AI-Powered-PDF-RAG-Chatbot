# R6.2 research database and metrics persistence

**R6.2 COMPLETE.** R6.1 is closed under the [owner-approved architecture and retention policy](R61-REPORT.md). R6.2 implements the independent persistence layer. Development started on `v1-anonymous` at `13f9c0d59507c1eaf82be1704546948498408033`, which remains HEAD.

## Storage and schema

Research persistence is disabled when `RESEARCH_METRICS_ROOT` is unset. To opt in, provision a dedicated, application-owned Linux directory with mode `0700` and use its absolute path. Keep it on a separate private volume outside all application, session, PDF, vector and historical storage roots. The runtime rejects overlapping paths, symbolic links, unsafe ownership/permissions, hard-linked database files, unexpected sidecars, and a second writer lease. The application does not provision the directory. The store uses only `research.sqlite3` and SQLite's transient rollback journal in that directory, both mode `0600`.

| Relation | Responsibility |
| --- | --- |
| `research_meta` | Monotonic UTC-day watermark for closing ingestion and retention windows. |
| `operational_event` | Independent UUIDv4, UTC day, contract version, metric, cohort and bucket. Only closed, metric-specific combinations are accepted. |
| `operational_daily_cell` | Counts by day, contract, metric, cohort and bucket. No individual observation identifiers. |
| `delivery_daily_count`, `health_flush_receipt` | Fixed delivery counters and one retry receipt, without visitor or observation identifiers. |
| `experiment_config`, `experiment_run`, `experiment_result` | Controlled types for approved experiment setup, provenance and results. Versioned profile keys resolve through the offline registry planned for R6.4. |

Schema V1 uses an application marker, `PRAGMA user_version`, STRICT tables, fixed constraints and `WITHOUT ROWID` keys. Bootstrap accepts an empty store and creates the entire schema transactionally. Reopens validate the marker, version and expected schema definition. Unknown versions and modified schemas disable persistence without replacing the database. A future migration must add an explicit version transition and backup/restore procedure.

SQLite is single-owner with a 250 ms busy timeout, DELETE rollback journal, FULL synchronous commits and foreign keys enabled. The writer inserts each valid event and increments its daily cell in one immediate transaction. A byte-for-byte duplicate is recognized by UUID; a conflicting reuse is counted invalid. The same UUID is retained on retry, including lost commit acknowledgements. Research has no connections or transactions that span another store. See [storage implementation](../backend/app/research/store.py) and [schema](../backend/app/research/schema.py).

## Retention and privacy

| Data | Approved policy and implementation |
| --- | --- |
| Temporary visitor data | Existing expiry of 1 hour of inactivity. Expiry has no research storage callback. |
| Sanitized operational events | Keep current UTC day and the preceding 29 days. Accept events for today and yesterday only. Once closed, a day stays closed after clock rollback, during restart, and after raw IDs have expired. |
| Aggregates | Keep current UTC day and the preceding 364 days, including delivery counters. Deleting event rows never decrements or recreates aggregated counts. |
| Approved controlled experiments | No time-based deletion. The trusted offline repository supports explicit operator deletion by run UUID, removing that run's results and its unused configuration in the same transaction. No dashboard or deletion API is exposed. |

The writer checks retention on connection and normally once per minute thereafter. Each transaction prunes up to 128 rows from each expiring relation using day indexes. The writer reschedules quickly if a batch reaches the limit. Locks, unavailable storage or process downtime can delay physical removal. SQLite secure deletion is enabled for database pages. Forensic erasure from journals, filesystem snapshots, backups and devices remains unverified. Operators must enforce the same retention on approved copies before using them.

Persistence validates exact observation types, contract enums and bucket ranges before enqueue and again before writing. SQLite also constrains stored dimensions. Unavailable values remain distinct from measured zero. There is no generic payload column or writable input for visitor text, identifiers, filenames, private-document hashes, embeddings, IP addresses, credentials or unsanitized errors. The queue accepts typed projections from trusted code. Production instrumentation must create UUIDs through the internal observation factory rather than reuse request, session or resource IDs. No ingestion endpoint accepts visitor data. Controlled experiments use separate, typed keys and digests for approved artifacts only. The offline provenance gate and curated registry are R6.4 work. No live data can be exported as a benchmark by this implementation. See [measurement contract](../backend/app/research/contract.py).

## Resource bounds and failure behavior

- One background writer per application, 1,024 queued observations, and up to 128 observations per transaction and in-flight retry batch. The foreground offer does bounded validation and an in-memory enqueue without database access or waiting for queue capacity. Full queues drop the new observation and increment a fixed loss counter.
- The database has a **24 MiB main-file page limit** and event and experiment writes check a **32 MiB available-space floor**. The rollback journal and filesystem allocation are outside the main-file cap. Deploy on a separately enforced volume quota sized for the database and journal together. The floor is an admission safeguard, and the application does not provision or enforce the volume's hard quota. Recovery, retention and health accounting still attempt bounded writes under the floor. Exhaustion drops telemetry, preserves committed rows and never evicts experiment results to make room.
- Contention and unavailable storage retry off the request path with a roughly two-second batch retry budget and bounded backoff. Failed admissions, confirmed drops and unresolved write outcomes are tracked separately. Delivery health uses one retriable receipt. Known losses remain visible in process while the database is unavailable and are persisted when possible. Sudden process exit can lose the volatile queue and unsaved health counts. Outage-time counters are attributed to the UTC day the snapshot is persisted.
- Shutdown stops admission immediately and allows up to two seconds to drain. A blocked SQLite call may outlive that deadline and retains its own connection and lease until it settles or the process exits. Research never extends session storage leases or gates startup, query success, or application health. Logs disclose only fixed status messages. See [writer](../backend/app/research/writer.py) and [application lifespan](../backend/app/main.py).

## Verification

Fresh verification used Linux, Python 3.13.18, the existing pinned test image and cached local embeddings, with network disabled and read-only source/model mounts. `pip check` passed. The initial focused run passed 31/31. The final focused run passed **33/33**, including the new store and writer cases, runtime configuration and selected-document SSE with isolated SQLite, Chroma and deterministic embeddings while the research root was unavailable. Tests cover transactional bootstrap, schema mismatch, concurrent producers, duplicate/conflicting IDs, lost commit acknowledgement, type and privacy checks, retained aggregate correctness, bounded pruning, independent session expiry, lock recovery, queue saturation, disk capacity, graceful draining and actual subprocess termination with hot-journal recovery.

The one fresh full backend run passed **721/721 with zero skips** in 367.49 seconds, up from 699 after adding 22 cases. The 12 existing multipart and dependency warnings remained. R5.6 Chromium and frozen-retrieval evidence are inherited. No browser suite was repeated. No model was downloaded and no paid API was used.

No disposable Docker containers, networks, volumes or images remain. All 33 historical volume names and labels match the R5.6 baseline. Only the three verification transcripts remain in `%TEMP%/docmind-r62-verification/reports/`. The Git index is empty, `git diff --check` passed, and the untracked `backend/requirements-relaxed.txt` hash matches the initial baseline.

## Scope and R6.3 handoff

R6.2 adds configuration and the persistence lifecycle only. It attaches no counters to production queries, indexing or admission. The retrieval baseline remains unfiltered Top-K = 4. Resource API opt-in and public-release gates are unchanged. The post-EOF Chromium discrepancy remains unresolved and real-model answer quality remains unverified. R8 still requires independent blind human annotation and metric reconciliation. R6.3 may instrument the approved boundaries and verify privacy at projection time after explicit approval.
