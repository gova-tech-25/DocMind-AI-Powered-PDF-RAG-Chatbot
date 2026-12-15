# R6.3 runtime instrumentation and latency measurement

**R6.3 COMPLETE.** Request-local measurement now covers the existing anonymous pipeline. `v1-anonymous` remains at `13f9c0d59507c1eaf82be1704546948498408033`; the changes build on the uncommitted R6.2 persistence layer.

## Measurement boundaries and availability

The query attempt is scoped to the matched request and then rebound to the SSE response. It carries elapsed durations, counts and fixed outcomes only. The exact temporary values stay within the active request, including its worker calls, and are discarded when it finishes. No new session field, response field or metrics endpoint is exposed. Index, upload and session admission observations are collected only when the research writer is configured.

| Measurement | Clock boundary and availability |
| --- | --- |
| PDF parsing | Parent dispatch of the isolated extraction to validated return. Includes parser IPC and excludes parser permit wait. |
| Chunking and document embedding | Chunk worker callable entry to successful return. Embedding adds successful encoder-call durations from each batch after acquiring its permit. The aggregate is available once all batches validate. |
| Index publication and index end-to-end | Publication starts after chunking and ends at verified, fenced READY commit. It includes embedding, permit waits and vector writes. Index end-to-end starts at matched route admission and ends when the handler returns or fails, including request-path cleanup. |
| Query embedding and vector retrieval | Query encoder and vector validation execute inside the worker timing. Retrieval starts before the selected-document probe and ends after rank validation, and can include intervening authorization checkpoints and worker scheduling. |
| Context and evidence retention | Context preparation measures the worker callable. Ranked evidence count and whole passages packed are separate counts. Packed / ranked is available only after a successful pack with nonzero ranked evidence. Retrieval-only requests skip context preparation. |
| Provider generation | Starts immediately before consuming the provider iterator and ends when the provider output closes. Time to first nonempty output ends at the first bounded, non-whitespace provider piece. Buffered providers may only expose their final response. |
| Response validation | Starts after the provider closes and includes the output-budget check and grounded answer validation. A failed validation has no completed duration, while completed generation latency remains available. |
| First SSE response and query end-to-end | The query clock starts at matched application route admission. First SSE response ends when ASGI send accepts the result frame. Start frames, heartbeats and output observed internally before validation do not establish SSE first response. End-to-end stops on the terminal frame, observed disconnect, send failure or an earlier HTTP failure. Browser receipt and later native work drain are outside that clock. |
| Tokens | Prompt counts come from the actual packed messages and output counts cover the provider text before rendering. A matching local tokenizer is labelled exact local, the existing fallback estimated. Provider-authoritative counts are unavailable on these adapters. Empty or interrupted output with no count is unavailable. |

All elapsed intervals use `perf_counter_ns()`. Persistent rows store a separate coarse UTC day and fixed buckets. Eligible measurements with no completed value use the unavailable bucket. Measured zero remains distinct. Admission, end-to-end, publication, embedding and first-response clocks overlap and must not be summed. The publication clock is broader than embedding plus vector writes. The provider and SSE first-output metrics use different starting boundaries.

A fresh retrieval emits no generation or context observations. A fresh generation can have no evidence and abstain without invoking a provider. A replay records its own transport timing and replay outcome, with no new embedding, provider, validation or turn-commit sample. Each attempt finalizes once. The commit outcome is captured separately from response delivery, so a connection lost after persistence can produce a cancelled delivery alongside a committed turn. A lost database acknowledgement remains unknown. Explicit abstention has its own validated status. Resource rejection uses fixed stage and reason categories, including wait expiry when the pool can distinguish it. A bare status code alone is never used to label admission. Batch upload counts the first quota refusal even if other files succeed.

## Projection, storage and privacy

Existing response and persistence code remains authoritative. [Runtime projection](../backend/app/research/runtime.py) submits independent UUIDv4 observations with a single fixed cohort and no original identifiers, raw text, paths, provider messages, or precise timestamps. It offers a bounded fixed set of observations at termination. Failed offers, overflow and persistence losses are reflected by the R6.2 health counters. A delivery exception increments a fixed counter directly, without enqueuing another event. Successful queries and their atomic turns remain independent of research persistence.

The response-validation latency adds one metric to the existing bucket contract. SQLite schema V2 upgrades a recognized V1 database transactionally, widening the two operational allowlists and preserving existing events, deduplication keys, aggregate cells and experiments. An unsuccessful migration leaves the old schema intact. Migration needs temporary room within the configured capacity. The database remains opt-in and the main SQLite file cap, queue and shutdown bounds stay in place. Deploy research on a separate filesystem quota covering the database, rollback journal and auxiliary files.

Visitor inactivity remains one hour. Sanitized events retain 30 UTC calendar days, operational aggregates 365, and approved controlled experiments remain subject to capacity and operator deletion with no automatic time limit.

## Verification and overhead

- **Focused:** 132/132 ingestion, query, persistence and configuration checks passed. A targeted rerun passed 35/35, including deterministic clocks, native whitespace before first output, buffered output, unavailable and estimated token counts, replay, disconnect before and after commit, queue overflow and the V1 migration. The final admission rerun passed 7/7 for the closed classification map and actual operation-capacity, pool-timeout and duplicate-in-flight responses.
- **Chromium:** 10/10 application SSE cases passed through private HTTPS using real nginx and Uvicorn. The isolated research SQLite database contained bucketed context, provider, validation and first-response measurements, and recorded cancellation, abstention and the controlled indexing admission refusal. Existing browser assertions still checked isolated evidence, replay, invalid output and lack of a partial turn.
- **Backend and dependencies:** Python 3.13.18 and `pip check` passed. The one complete backend run passed **733/733 with zero skips** and 12 existing warnings. It started before the final additive admission labels for operation-slot exhaustion and work-in-flight guards. The 7-case rerun used the final source and tests for those labels.

The timing comparison used four sequential, fresh Linux containers in before–after–after–before order. Each used the same PDF, deterministic embeddings and buffered local provider, private SQLite/Chroma stores, and an enabled research writer. The before version used the R6.2 source snapshot. Both versions warmed up before measurement. In-process HTTP wall times include route handling, SSE formatting and application send; they exclude browser networking. The benchmark ran separately from the full backend suite.

| Operation | Samples per version | Before median / p95 | After median / p95 | Median difference |
| --- | ---: | ---: | ---: | ---: |
| PDF indexing to READY | 24 | 536.717 / 779.452 ms | 523.933 / 737.242 ms | −12.784 ms |
| Retrieval SSE | 120 | 50.065 / 82.967 ms | 56.748 / 86.374 ms | +6.683 ms |
| Buffered generation SSE | 120 | 55.590 / 99.991 ms | 61.460 / 88.693 ms | +5.870 ms |

The two before runs varied substantially. Retrieval medians ranged from 38.036 to 61.271 ms and generation medians from 42.007 to 69.578 ms. These differences are larger than the pooled median changes, so this run cannot isolate an instrumentation-only effect or establish a latency guarantee. Each after run persisted 1,942 observations and each before run zero. Samples and transcripts are in `%TEMP%/docmind-r63-verification/reports/`.

The temporary browser infrastructure was removed. The comparison snapshot under `%TEMP%/docmind-r63-verification/baseline/` remains because the execution policy rejected the verified PowerShell directory removal. The directory contains 53 Python source files. The credential-marker scan found no matches.

## Limits and handoff

Instrumentation covers recognized application routes. Requests refused before reaching those routes, lost in-process observations after abrupt shutdown, latency at the browser and ground-truth quality on visitor queries are outside this measurement. The separate research delivery health series reports known gaps. Source before/after timing uses synthetic requests, local fixtures and controlled deterministic work, with no external provider or new model download. Production search remains unfiltered Top-K = 4 and the optional resource APIs stay opt-in. Real-model answer quality remains unverified, independent blind annotation and metric reconciliation remain mandatory at R8, and the historical Chromium post-EOF discrepancy and public-release gate remain open. R6.4 can use the existing experiment tables for approved offline fixture and protocol registration after explicit approval.
