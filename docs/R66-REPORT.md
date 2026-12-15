# R6.6 integrated verification and local checkpoint

**R6.6 COMPLETE. Overall R6 is COMPLETE.** This checkpoint consolidates the metrics work on `v1-anonymous` from `13f9c0d59507c1eaf82be1704546948498408033`. The [R7 handoff](R7-HANDOFF.md) describes the endpoint contracts and access boundaries.

| Milestone | Checkpoint scope |
| --- | --- |
| [R6.1 specification](R61-REPORT.md) | Approved persistence allowlist, measurement contracts, cohort suppression, privacy architecture and retention. |
| [R6.2 persistence](R62-REPORT.md) | Separate opt-in SQLite, bounded writer, independent event IDs, atomic deduplication, retention and failure isolation. |
| [R6.3 instrumentation](R63-REPORT.md) | Request-local timing and counts, including separate provider output and SSE delivery boundaries, with only allowlisted buckets projected to research. |
| [R6.4 benchmarks](R64-REPORT.md) | Local operator CLI, sealed R5 fixtures and split provenance, independently identifiable repetitions and transactional results. |
| [R6.5 contracts](R65-REPORT.md) | Temporary owner-only reads and a separate private Unix-socket API with suppressed weekly aggregates and approved benchmark summaries. |
| R6.6 verification | Integrated runtime, privacy, retention, contracts, frozen evaluation and checkpoint. |

## Retention and privacy boundaries

The approved limits are one hour of visitor inactivity, 30 days of sanitized events, 365 days of aggregates, and no time-based expiry for approved experiments subject to storage bounds and operator deletion. Research storage is disabled when unset and uses a separate Linux root when enabled. RAG response delivery has no dependency on a research write. The 24 MiB SQLite page limit applies to the main database. The separate filesystem quota must cover the database, rollback journal and auxiliary files.

Temporary metrics use the active visitor's existing authorization and do not extend inactivity. The private dashboard uses only sealed, non-overlapping UTC weeks with fixed metrics, count intervals and complementary suppression. Positive cohorts smaller than 20 operations are withheld under the published partition rules. This is a bounded disclosure control. It is not a formal anonymity guarantee against external information. The operator CLI remains the only managed interface for experiment execution and deletion.

## Verification

- **Live ownership and persistence.** A disposable PDF-to-SSE query produced 22 operational observations. The SQLite event schema contained exactly `event_id`, `day`, `contract`, `metric`, `cohort` and `bucket`. None of seven fixture markers covering a question, filename, identifiers and credentials appeared in the database. A foreign owner could not read the query metrics. The authorized lookup left expiry unchanged and failed at the exact one-hour boundary. The public app rejected both private dashboard routes.
- **Retention and deduplication.** Restarted storage retained operational rows on day 29, pruned them at day 30, preserved aggregate counts until day 365, and refused a replay into the closed day. A repeated observation ID counted once. The backend suite exercises queue overflow, storage-disabled and unavailable operation, lost acknowledgements, hot journal recovery, experiment retention and shutdown.
- **Private and browser contracts.** The real mode-0600 Unix socket served 80 synthetic requests and removed its socket on graceful shutdown. Under concurrent verification load, the 2,940-cell fixture measured 81.34 ms median, 263.99 ms p95 and a maximum response of 28,149 bytes. These timings include scheduling and are not a SQLite execution bound. Chromium passed 10/10 private-HTTPS SSE cases. The six OpenAPI profiles matched the frozen contracts with the one authorized owner-metrics addition in the query profile. The private dashboard schemas remained separate.
- **Dependencies and frontend.** Python 3.13.18 matched all 141 active backend pins, passed `pip check` and passed the legacy evaluator self-test. All 37 direct frontend packages matched the installed lockfile. The frontend passed 4/4 unit tests, type checking and production build.
- **Full backend regression.** The one fresh run passed 752/752 with zero skips and 12 existing warnings. Controlled evaluation and verification used cached local models or deterministic synthetic fixtures. No paid API use or new model downloads occurred.
- **Frozen decisions.** The R5.2 cutoff evaluation and R5.3 held-out deduplication decision matched the archived results from digest-verified evidence. The cutoff gate still failed and the deduplication decision still selected the baseline. The fresh CLI ran all three approved profiles across four completed runs. It reproduced 40 dense quality cells, 14 split R5.2 cells and 12 grounding cells, with 16 fresh timing cells. The sealed-input grounding replay matched all 12 cells exactly and kept real-model correctness unavailable. A repeated run ID returned its prior result, an independent ID recorded a new run, and a forced timeout kept partial results out. No cutoff or policy was retuned.

Historical R6.3 timing evidence remains inherited. Its pooled medians changed +6.683 ms for retrieval and +5.870 ms for buffered generation, below the observed between-baseline variation. This comparison did not isolate instrumentation overhead.

## Git checkpoint and cleanup

The single local checkpoint `feat(metrics): complete privacy-preserving research analytics` contains 40 explicitly reviewed paths. It includes the research persistence, runtime instrumentation, offline operator tools, private and owner-only contracts, tests and R6 documentation. The final Git SHA and complete added/modified inventory are recorded in `%TEMP%/docmind-r66-verification/reports/git-checkpoint.json`. The index is empty and the only working-tree entry is the unchanged untracked `backend/requirements-relaxed.txt`. All other refs and frozen baselines were preserved.

The disposable containers, networks, volumes and images are absent. All 33 historical Docker volume names and labels matched. Only sanitized reports remain in the R6.6 verification directory. The normal frontend build used the workspace's ignored `dist` directory. No database, rollback journal, model cache, credential or temporary asset was staged.

## Limitations and R7 readiness

Production stays unfiltered Top-K = 4. Fixed thresholding, deduplication and refill remain disabled. Resource APIs remain opt-in. Real-model answer quality remains unverified, and R5.2's AI-assisted annotation history does not satisfy the independent blind human validation and frozen-cutoff reconciliation required at R8. The unresolved post-EOF Chromium cancellation discrepancy and public-release gate remain in force. The source-only R6.3 snapshot remains at `%TEMP%/docmind-r63-verification/baseline/` after its earlier execution-policy rejection. R6.6 did not attempt to remove it.
