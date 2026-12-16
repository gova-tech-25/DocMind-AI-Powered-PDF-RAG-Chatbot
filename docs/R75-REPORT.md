# R7.5 — Per-query performance

**Status** COMPLETE.

Query performance is a collapsed disclosure on each assistant response and on the most recent attempt that did not restore a committed turn. The panel reads the existing owner-only endpoint on expansion. Chat remains usable when measurements are missing or the metrics service fails.

## API and field mapping

The browser sends a passive same-origin `GET /api/v1/session/conversations/{id}/query/metrics` with `X-DocMind-Query-Id` and a no-store request policy. The UUID comes from the committed message, or from the matching in-memory attempt after the stream and history reconciliation settle. Server authorization still requires the active cookie and conversation owner. The client validates schema version, response mode, durations, enum values and count bounds.

| API field | Display and meaning |
| --- | --- |
| `embed_ms`, `retrieval_ms`, `context_ms`, `generation_ms`, `validation_ms` | Query embedding, vector retrieval, context preparation, generation and response validation. Each is shown in milliseconds. Independent bars compare measured stages against the longest measured stage. Stages can overlap. |
| `provider_first_output_ms`, `provider_delivery` | Time to first provider output and provider delivery mode. Native provider chunks are still buffered by DocMind before client delivery. |
| `first_response_ms` | First server SSE response. This measurement excludes browser rendering. |
| `end_to_end_ms` | Measured end-to-end request duration in milliseconds. |
| `evidence_retrieved`, `evidence_in_prompt` | Retrieved and included passages. Omitted is retrieved minus included and is displayed only when both values are available. |
| `prompt_tokens`, `output_tokens` | Input and output counts, labelled estimated, exact local or exact provider as reported. |
| `mode`, `status`, `delivery`, `answer_status` | Response mode, query outcome, transport outcome and answer outcome when reported. Completion, cancellation, failure and rejection are distinct. |

Missing measurements display as unavailable. Numeric zero is preserved. A legacy response without an original UUID or an unsupported schema version has an explicit unsupported state. The interface displays recorded performance and outcome data.

## Association and privacy

Only expanded panels trigger reads. One conversation-local memory cache shares in-flight and completed data by query UUID and mode. Confirmed replay reuses the original data. When a retry starts a fresh execution, earlier cached metrics for that UUID are invalidated. One brief retry on 404 allows terminal projection to finish. Reads are capped at three concurrent requests per conversation, with a 32-record cache and a five-second deadline per HTTP request. There is no metrics polling. Explicit retry is available for missing data, an error or temporary concurrency pressure.

Refresh starts with collapsed panels and can reacquire records using committed history. Failure or cancellation records can be inspected while their in-memory attempt is available. A 401 initiates the existing session reconciliation. Session expiry, termination and navigation away from the conversation abort outstanding reads and discard the cache. A late response cannot publish into a different conversation or session generation. No metrics or identifiers are written to browser storage. The protected read does not extend the one-hour inactivity deadline.

## Changed files

| Path | Change |
| --- | --- |
| [Query metrics feature](../frontend/src/features/query-metrics) | Runtime-validated transport, bounded request/cache lifecycle, native disclosure, responsive timing comparison and unit tests. |
| [Chat panel](../frontend/src/features/chat/chat-panel.tsx), [chat lifecycle](../frontend/src/features/chat/use-chat.ts) | Panels on committed turns and the latest noncommitted attempt, including same-ID replay handling. |
| [Chromium coverage](../frontend/e2e/query-metrics.spec.ts) | Request association, restoration, data states, keyboard and mobile behavior, replay and stale-response checks. |
| This report, [project state](../PROJECT_STATE.md) and `docs/assets/r75-*.png` | Milestone record and visual evidence. |

## Verification

| Fresh check | Result |
| --- | --- |
| Frontend unit tests | **53/53**. Eleven new cases verify the owner-request shape, response validation, bounded 404 retry, session invalidation, concurrent reads, deduplication and stale-response fencing. |
| Chromium against the production build | **23/23**. Four new cases cover keyboard expansion, mobile layout, restoration, availability states, zero and token provenance, replay, failure isolation and expiry. All 19 existing session, document and chat cases passed again. |
| Production build over pinned HTTPS to Uvicorn, SQLite and Chroma | **5/5 scenario groups**. Verified lazy retrieval and passive restoration, deterministic generation and estimated tokens, replay and foreign-owner denial, genuine failed and cancelled terminal records, and real expiry during a pending read. |
| Type checking, lint and production build | Passed. Four existing React Fast Refresh warnings and two Zod build annotation warnings remain. |

The 754 backend tests and seven R7.4 HTTPS scenario groups are inherited. R7.5 changed no backend code, API contract or dependency manifest. The live fixture used a synthetic PDF, deterministic embeddings, a deterministic local provider and an internal Docker network. It made zero paid API calls and downloaded no models.

Both screenshots match the rendered fixture and contain synthetic material. The measured durations describe that test run. Disposable containers, private stores, network, TLS key and certificate were removed. Sanitized logs and fixture scripts remain under `%TEMP%/docmind-r75-verification`. Git remains on `v1-anonymous` at `ce1ed3e5b4af38951420d4dea76d363f5e32ee0e` with no staged changes. `git diff --check` passed. The untracked `backend/requirements-relaxed.txt` retains its original hash. Historical storage was outside the fixture.

[Desktop performance panels](assets/r75-desktop.png) · [Mobile performance panels](assets/r75-mobile.png)

## Limitations and R7.6 readiness

The server projection is temporary and process-local. A 404 is intentionally ambiguous and may reflect finalization lag, eviction, expiry or loss on restart. An attempt that never reached the server has no server timings. A retrieved count can exist without a prompt count. Cached readings remain local to the mounted conversation. The historical Chromium post-EOF cancellation discrepancy and public-release restrictions remain open. Deterministic provider verification leaves real-model answer quality unverified.

R7.6 requires explicit approval before implementing the research dashboard. The private Unix-socket boundary, suppression rules and separate filesystem quota requirement still apply. The staff access policy and browser-facing adapter require a separate decision. Preserve unfiltered Top-K = 4, opt-in resource gates, historical storage and frozen baselines. Independent blind human validation remains mandatory for R8.
