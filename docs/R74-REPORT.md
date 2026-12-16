# R7.4 — Chat, SSE and citations

**Status** COMPLETE.

The anonymous workspace uses the existing document selection and conversation routes. The composer accepts questions for a reviewed scope, shows the pending request separately from saved history, and distinguishes retrieved passages from validated generation. Conversations, questions, responses, citation excerpts and retry details stay in memory or the existing temporary server database.

## Scope, persistence and access

- The browser rechecks the active cookie and reads the conversation's ordered selection through `GET .../documents?for_query=true`. The server checks READY status, index format, and page and chunk eligibility. The browser compares the returned IDs with the reviewed scope and sends its opaque revision as `expected_scope`.
- The existing POST SSE endpoint compares that revision before embedding or replay. It still checks physical index integrity and owner scope at execution, and rechecks the same snapshot at commit and delivery. Changes and unavailable indexes require review. The browser never substitutes PDFs. Earlier API callers retain the original request format.
- The browser loads up to 20 recent committed messages per page and offers earlier messages up to its 200-message display limit. The opt-in latest view preserves the stored response mode, answer status, citation metadata and assistant request identifier. The forward history contract remains unchanged. Refresh and cross-tab signals trigger passive reads.
- Start, Stop, and same-request retry operate on one in-memory attempt. Retrying keeps the original request ID, normalized question, response mode and reviewed revision. A new submission creates a new ID. Lost delivery triggers an authoritative history check. A previously committed turn can reappear and clear the matching draft. Completed replays merge by persisted message ID. Retry across a browser refresh relies on the saved history because pending attempt IDs are not stored in browser storage.
- Sources use returned filenames, page references and excerpts. When the PDF is still available, the source links to its row and to the existing authorized attachment endpoint. When it is withdrawn, the historical source remains readable. The UI renders document and model text as plain React text. It creates neither executable markup nor links from response content.

## SSE lifecycle

| Input | Action |
| --- | --- |
| `start` | Mark processing. The current backend sends this before work, so the UI does not infer retrieval or generation progress. |
| Heartbeat or comment | Keep waiting without changing the rendered response. |
| `delta` | Recognize the frame but discard provisional content. Anonymous generation is buffered and checked by the server. |
| `response` | Validate mode, request identity, result shape, citation provenance and selected document IDs. Hold the result until a matching completion. |
| `complete` | Validate the persisted pair against the question and response. Render the saved turn, then reconcile history. |
| `cancelled` or `error` | Present a fixed status or allowlisted failure message. Check history for a committed turn. |
| EOF, malformed data, wrong request or mode, transport failure, local Stop | Discard the provisional result. Check history and offer a same-ID retry when its original scope remains eligible. |

The anonymous decoder bounds response bytes and frame length, handles split CRLF and UTF-8 sequences, and accepts multiple frames in a chunk. It requires a matching terminal event. Abort or confirmed expiry clears the active request and session-generation fencing prevents late results from restoring the private view. Confirmation of a Stop and rollback remain separate because the server may already have committed.

## Files changed

| Path | Change |
| --- | --- |
| [Frontend chat feature](../frontend/src/features/chat) | Typed API, bounded protocol, session-owned chat state, accessible composer, history and source inspector. |
| [Shared SSE framing](../frontend/src/lib/query-stream.ts) | Opt-in strict frame and byte bounds. Previous callers keep their framing behavior. |
| [Workspace](../frontend/src/features/workspace/anonymous-app.tsx) and [document list](../frontend/src/features/documents/documents-panel.tsx) | Composer routing and keyboard focus on citation targets. |
| [Chromium chat cases](../frontend/e2e/anonymous-chat.spec.ts) | Production-build UI, status, retry, unsafe-content and expiry coverage. |
| [Conversation](../backend/app/api/v1/session_conversations.py) and [query](../backend/app/api/v1/session_query.py) contracts, [query execution](../backend/app/sessions/query.py), [history repository](../backend/app/sessions/resources.py) and [HTTP boundary](../backend/app/sessions/http.py) | Additive scoped metadata, recent history and the expected-scope check. Extend the query-string allowlist only for the relevant owner-scoped reads. |
| [Backend scope tests](../backend/tests/test_session_query.py), [query contract guide](session-query.md) and [project state](../PROJECT_STATE.md) | Regression coverage, API documentation and milestone record. |

## Limitations and R7.5 readiness

The historical Chromium post-EOF cancellation discrepancy and public-release restrictions remain open. The fresh cancellation fixture checks a **pre-commit** Stop and an independently controlled committed-but-undelivered turn. Those scenarios do not resolve historical transport event ordering. Validated generation uses bounded buffered output. Semantic answer quality with a real generation model remains unverified.

R7.5 can use the committed query request identity and owner-scoped R6.5 metrics contract after explicit approval. Preserve unfiltered Top-K = 4, opt-in resource and generation gates, the separate research filesystem quota, frozen baselines and historical storage. Independent blind human validation remains mandatory for R8.

## Verification

| Check | Result |
| --- | --- |
| Frontend unit tests | **42/42**. Fifteen new protocol cases cover fragmented UTF-8 and CRLF, multiple frames, data limits, rejected identity and mode, provenance, heartbeats, early EOF, explicit no evidence, cancellation and errors. |
| Chromium against the production build | **19/19**. Five new chat cases cover scoped retrieval, revision changes, restored history and deleted sources, replay, buffered response states, unsafe content, duplicate submission, Stop and expiry. All 14 R7.2 and R7.3 cases passed again. |
| Production build over pinned HTTPS to real Uvicorn, SQLite and Chroma | **7/7 scenario groups**. Selected-PDF retrieval and download, foreign-owner denial, a selection race at POST, deterministic buffered generation with restore and peer refresh, committed EOF recovery and replay, pre-commit Chromium Stop, and session expiry during query processing. |
| Type checking, lint and production build | Passed. Four existing React Fast Refresh warnings and two dependency comment-annotation warnings remain. |
| Focused backend regression | **9/9**. Covers the secured preflight and history views, stale selection before embedding, import isolation and parser-process crash recovery. |
| Full backend regression | **754/754**, zero skips. Python 3.13.18 and `pip check` passed. The suite reported 12 warnings. |

Commands used were `npm run test:unit -- --pool=forks --poolOptions.forks.singleFork`, `npm run lint`, `npm run build`, and `npm run test:e2e -- --workers=1 --timeout=25000` against Vite preview. The backend ran `python -m pytest -q -ra -p no:cacheprovider /source/tests` in an isolated Linux container, using the cached approved MiniLM revision read-only. The earlier 10 Chromium backend SSE cases and six R7.3 live document scenario groups are inherited.

The initial regression caught two new tests blocked by the old query-parameter allowlist and an eager conversation-route import reaching the database stack. The backend changes fixed the allowlist and deferred the query-service import. The existing parser-parent crash check failed in the first runner, which lacked an init reaper. It passed in the unchanged focused test under Docker `--init`. The initial browser run caught a citation focus regression and an assertion that read the recorded request before the preflight completed. Both assertions were preserved.

The HTTPS fixture used an internal network, synthetic PDFs, deterministic embeddings and a deterministic local generator. It made zero paid API requests and downloaded no model. An earlier Playwright forwarding attempt printed disposable request headers after Node rejected the fixture certificate. The session store was reset, the fixture certificate was trusted explicitly for forwarding, and the retained logs were checked for header values. The live pre-commit Stop and expiry cases ran without an extra response reader.

[Desktop conversation](assets/r74-desktop.png) · [Mobile conversation](assets/r74-mobile.png)

Owned Docker containers and network, the disposable session stores, and the TLS private key and certificate were removed. Sanitized evidence and fixture code remain under `%TEMP%/docmind-r74-verification`. Git remains on `v1-anonymous` at `ce1ed3e5b4af38951420d4dea76d363f5e32ee0e` with no staged changes. `git diff --check` passed. The dependency manifests and the untracked `backend/requirements-relaxed.txt` are unchanged. The fixture only mounted the approved model cache read-only and left historical application storage outside the test stack.
