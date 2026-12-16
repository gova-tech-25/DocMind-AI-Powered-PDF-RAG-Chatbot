# R7.3 — PDF management and document selection

**Status** COMPLETE. The anonymous workspace can upload, index, download and delete session-owned PDFs. Visitors can select eligible PDFs and restore the saved scope after refresh. The conversation route exposes the selected scope for R7.4. Resource APIs still require private opt-in.

## API and UI behavior

| Operation | Contract and frontend behavior |
| --- | --- |
| List and refresh | GET the owner-scoped document list in bounded pages. Poll visible tabs every 15 seconds and reconcile on focus or a peer signal. Read the authoritative selection and recheck session identity before publishing results. |
| Upload | Use multipart `file` for a single PDF or repeated `files` for a batch. The picker and drop target check extension, nonempty payload and size. One mutation runs at a time per tab. Batches use up to five PDFs and at most 100 MiB of PDF payload per request. Preserve per-file outcomes. Show measured transfer progress and a separate wait for confirmation. |
| Index and retry | POST the existing index endpoint explicitly. Only server-confirmed READY records with page and chunk counts are selectable. A stored `processing` row could be waiting or interrupted. The active request is shown separately and has indeterminate progress. |
| Interruption | Stop aborts the browser request. A completed backend write may still appear. Refresh before accepting another mutation and let the visitor choose a retry. |
| Download and delete | Use the existing protected PDF attachment endpoint. Deletion requires an explicit confirmation. A successful DELETE verifies cleanup and withdraws the document from scope. A retained tombstone remains visible as withdrawn, with a cleanup check. |
| Selection | Read and replace ordered `document_ids` through the existing conversation endpoint. Use the explicit conversation ID when supplied. Otherwise discover or lazily create one temporary `Document workspace` conversation for this purpose. Compare the saved order under a same-origin Web Lock before writing. Refuse a stale replacement or an ambiguous default scope. |

The workspace never substitutes another PDF when a saved selection becomes unavailable. It marks that scope ineligible and offers an explicit removal of unavailable entries. A server-confirmed deletion removes its associations automatically. Selection can be cleared explicitly.

## Limits and privacy

The UI describes the current defaults of eight PDFs, 50 MiB per PDF and 100 MiB of PDF payload per session. Per-PDF defaults are 1,000 pages, 64,000 extracted characters per page, 4 million extracted characters total and 4,096 chunks. Session defaults are 8 million extracted characters, 8,192 chunks and 8,192 vectors. The scope UI also enforces the 16-document and 16,384-chunk query bounds. Live server configuration and reservations remain authoritative. The displayed payload comes from finalized, non-withdrawn metadata. Physical usage and pending charges are separate.

Cookies and CSRF follow the existing session boundary. Passive reads and document mutations preserve the R7.2 activity policy. One-hour inactivity remains server-owned. Session-generation fencing and request abort prevent late responses from restoring private UI state. A peer signal carries only a refresh instruction. Documents, filenames, selections and credentials stay out of browser storage. The native attachment download uses the server's authorization and avoids creating object URLs.

## Changed files

| Path | Change |
| --- | --- |
| [Document feature](../frontend/src/features/documents) | Validated API transport, bounded upload batching, owner-scoped state, scope reconciliation, controls, layout and unit tests. |
| [Anonymous workspace](../frontend/src/features/workspace/anonymous-app.tsx) | Document library and sidebar, selection summary, route-bound scope and private state reset. |
| [Session controller](../frontend/src/features/session/session-controller.ts) and [tests](../frontend/src/features/session/session-controller.test.ts) | Resource CSRF and session-generation fence. |
| [Chromium document suite](../frontend/e2e/anonymous-documents.spec.ts) | Browser scenarios against the production build with controlled API responses. |
| [Project state](../PROJECT_STATE.md), this report and `docs/assets/r73-*.png` | Milestone record and screenshots using synthetic PDFs. |

## Fresh verification

| Check | Result |
| --- | --- |
| Frontend unit tests | **27/27**. Seven new cases cover limits, scope, sanitized error handling and the resource session fence. Twenty existing cases were also rerun. |
| Production-build Chromium tests | **14/14**. Six new document cases cover picker and drop, batch outcomes and quota handling, selection and deletion, stale writes, cancelled uploads, passive polling and expiry with delayed results. All eight R7.2 lifecycle cases passed again. |
| Live pinned HTTPS with nginx, Uvicorn, SQLite and Chroma | **6/6 scenario groups**. Verified single and multipart uploads, real isolated PDF parsing and indexing with deterministic embeddings, authorized attachment and restored selection, cross-owner denial, two-tab withdrawal, malformed PDF handling, real quota rejection, passive refresh and expiry during an index request. |
| Type check, lint, production build | Passed. Lint reported four existing React Fast Refresh warnings. Rollup reported two annotation warnings in the existing Zod dependency. |

The 752 backend tests, 10 Chromium SSE cases and six prior HTTPS session scenario groups are inherited. Backend source and endpoint contracts were outside this phase. Live verification used disposable private stores, a controlled clock, synthetic PDFs and deterministic embeddings on an internal Docker network. No paid API or model download was used.

All owned Docker resources and the disposable TLS private key and certificate were removed. Sanitized fixture scripts, public-key material and test evidence remain under `%TEMP%/docmind-r73-verification`. Both repository screenshots match the captured evidence. Git remains on `v1-anonymous` at `ce1ed3e5b4af38951420d4dea76d363f5e32ee0e` with no staged changes. `git diff --check` passed and `backend/requirements-relaxed.txt` remains unchanged and untracked. The verification stack did not mount historical storage.

[Desktop workspace, 1440 × 900](assets/r73-desktop.png) · [Mobile workspace, 390 × 844](assets/r73-mobile.png)

## Limitations and R7.4 readiness

There is no public index fingerprint, exact job percentage, configured quota discovery or physical storage usage field in the document contract. R7.4 must validate the current scope through the query service, including index compatibility, before sending. Browser contexts without Web Locks can read scope and use document operations but cannot replace the saved selection safely. The lock coordinates participating same-origin tabs. Independent API clients remain subject to the backend's whole-selection replacement contract.

R7.4 can build on the saved scope and session-generation fence once authorized. Conversation history, chat, streaming and citation inspection remain separate work. Top-K remains 4. The historical Chromium cancellation discrepancy, research filesystem quota requirement, unverified real-model quality and public-release restrictions remain open. Independent blind human validation remains mandatory for R8.
