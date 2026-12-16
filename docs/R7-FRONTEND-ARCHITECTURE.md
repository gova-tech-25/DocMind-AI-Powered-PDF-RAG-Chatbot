# DocMind V1 frontend architecture proposal

R7.1 designs the anonymous workspace against the verified R6 backend. Routes, feature boundaries, visual decisions and future test gates in this document require owner approval before implementation.

## Routes and application structure

| Route | Proposed behavior |
| --- | --- |
| `/` | Anonymous workspace entry. Restore the cookie session, then open its conversation list or show **Start anonymous session** if the restore returns 401. |
| `/chat` | Workspace, including the conversation picker, document library and an empty conversation state. Create a conversation on explicit intent. |
| `/chat/:conversationId` | Restore the owned conversation, selection and persisted history on refresh. Treat invalid, missing and foreign IDs as unavailable. Offer the conversation list. |
| `/documents` | Full-width view of the same session document library for narrow layouts or focused management. Return to the originating chat using in-memory router state when present. |
| `/login`, `/register`, `/settings` | Replace old page locations with the anonymous entry. Run the existing targeted legacy credential cleanup on app bootstrap. |
| `/analytics` | Single anonymous dashboard on the workspace origin. The browser can open it independently of the visitor session. Data release requires the explicitly enabled read-only adapter. |
| Unmatched paths | Accessible 404 with a link to the workspace. |

Use React Router for deep links and native browser navigation. The chat ID in the address bar serves route restoration. Clear an obsolete chat URL on terminal session state via replacement navigation. On a fresh route without a chat ID, load the server's conversation list and let the visitor choose. Cursor order is not a guarantee of recency.

```text
main.tsx → DocMindApp
  AppErrorBoundary → Router → ThemeProvider → QueryClientProvider
    AnonymousWorkspace → SessionProvider → SessionBoundary → WorkspaceLayout
      Header → WorkspaceNavigation + SessionStatus
      WorkspaceRail → ConversationList + DocumentLibrary
      RouteOutlet → ConversationWorkspace | DocumentsPage
        ConversationWorkspace → SelectionSummary + MessageHistory + Composer
        MessageHistory → QueryTurn → CitationList + QueryMetricsDisclosure
      EvidenceInspector → PassageSource + DownloadAction
    StaffAnalyticsApp → StaffAccessBoundary → AnalyticsPage
      WeekPicker + OperationalMetrics + ApprovedBenchmarkSummaries
```

The dashboard shares the visitor workspace deployment and design tokens. Its route owns its request lifecycle and render boundary. Reuse compatible primitives for buttons, inputs and status badges.

```text
frontend/src/
  app/                  route definitions, providers, layouts, top-level error handling
  features/session/     restore, explicit bootstrap, inactivity, invalidation
  features/documents/   library, bounded uploads, indexing, delete
  features/chat/        conversation, history, selection, composer, stream decoder
  features/evidence/    citations, passage inspector, protected download
  features/query-metrics/  owner metrics lookup and display
  features/analytics/   dashboard, versioned transport and controlled comparisons
  shared/api/           transport, runtime schemas, safe error taxonomy
  shared/ui/            accessible primitives and design tokens
```

The paths are proposed ownership boundaries. Existing reusable helpers may stay in place if the dependency direction remains clear. Feature adapters own schemas specific to their endpoints. Shared transport stays independent of feature UI.

## State and lifecycle

| State owner | Responsibilities |
| --- | --- |
| Session provider | In-memory session state, CSRF token, expiry estimate, session generation counter and cancellation root. Single-flight restore and bootstrap across mounts in one app. |
| Server state | Session-generation-scoped state for private conversation and document data. The dashboard uses independent, abortable requests for released aggregates and benchmark summaries. |
| Workspace feature state | Draft, active stream attempt, response preview, selected citation, upload and index tasks, open disclosures and transient metrics lookup. Clear sensitive state at terminal session transition. |
| Route and preferences | Route controls the selected conversation. Store only non-sensitive preferences such as appearance if approved. Keep credentials, drafts, request IDs, messages, document data, metrics and selections out of persistent browser caches. |

**Session transitions.** `restoring → active | no session | unavailable`. A 401 at initial restore means there is no active session to display and does not establish whether this is the visitor's first visit. Render the workspace shell with **Start anonymous session** as a deliberate, account-free action. On approval of this proposed flow, send one bodyless POST from that action. On reload, restore the active session before loading its route. A newly ended session becomes `expired` or `ended` and offers **Start new session**. Retry a failed restore before deciding whether to create. A failed or ambiguous bootstrap first reconciles via GET. If an active cookie appeared in another tab, retain that session and obtain CSRF from GET. Preserve explicit intent, rather than silently opening a new session after expiry or ambiguous results.

Use the returned ISO `expires_at` as the server deadline. A local timer only drives display and conservative blocking. After tab resume or an apparent expiry, use passive GET to reconcile authoritative status, including any renewal by another tab. A 401 aborts operations, fences stale completions, clears owner resources and replaces obsolete chat routes. Treat network, 429 and 503 responses as retryable or unavailable within the current context rather than proof of expiry. Ending a session uses CSRF-protected DELETE and waits for confirmation before claiming it ended.

Only trusted, deliberate interactions can trigger a bounded and coalesced `POST /session/activity`; propose one in-flight call and a minimum 60-second interval per tab during meaningful use, with no background heartbeat. Actual session renewal follows the response deadline. Passive reads, polling, page visibility, pointer motion and SSE traffic do not themselves renew expiry. On focus or peer lifecycle notification reconcile with GET. A browser-native same-origin lock may serialize bootstrap where supported, with an explicit reconciliation fallback elsewhere. Cookie sharing across tabs is not proof that deadlines, selections or cache state are current.

**Documents and selection.** A local file transitions through `queued → uploading → accepted | rejected | outcome unknown`. Accepted PDFs generally arrive with server status `processing` before an explicit indexing call. Track **Awaiting indexing**, **Indexing**, and **Checking status** using local request state plus the authoritative server record. The single `processing` value cannot identify a recovered job's stage or percent complete. When ready, publish the server counts. Map `error` to actionable safe copy, and `deleting` or cleanup-pending to an ineligible row. Reconcile ambiguous batch, indexing and deletion outcomes against server metadata before offering another mutation. A 503 before admission may be safely retried on explicit intent after its indicated delay. A failed upload may have accepted earlier batch items.

Use serial bounded multipart batches and a bounded indexing queue. The backend's active settings remain authoritative. Current defaults are 50 MiB per PDF, five files and 105 MiB total request body for a batch, with a separate 52 MiB single-request cap and eight documents or 100 MiB of PDF bytes per session. Account for multipart overhead. Send each PDF using `file` for one PDF or repeated `files` fields for a batch. Preserve upload order and per-item outcomes. Confirm selection via server GET/PUT, and disable Send while a replacement is pending or the selected set is empty or ineligible. Do not silently widen or substitute scope. Use document metadata and query constraints for hints. The server validates index compatibility and authoritative state. Revalidate selection after deletion, reindexing or server scope conflicts.

**Streaming and recovery.** Use POST with Fetch and per-attempt AbortController. Capture the current session generation, conversation, request UUID, normalized question, mode and ordered selection. Reuse the transport framing in `consumeEventStream` where compatible, with a separate runtime-validated anonymous decoder. Bound bytes, frame length and accepted event sequence against verified response limits during R7.4. Bind events to request UUID and mode, reject invalid payloads and avoid an unbounded stream buffer.

`idle → sending → started → response received → complete` is the normal success path. A server error or cancellation may arrive before start. The response is a preview pending terminal completion. Only an accepted complete event supplies the persisted turn pair. Merge it by stable message ID and reconcile history without duplicates. A lost connection, malformed event or EOF before terminal leaves delivery uncertain even when the server committed. A local Stop aborts Fetch and requests cancellation; preserve this distinction in the UI until reconciliation. Do not abort deliberately after accepted completion. Verify parser reader cleanup and post-EOF transport ordering separately in the affected browser suite.

Halt one stream when leaving the owning conversation, changing session or unmounting its workspace. Cancel or gate stale reads and ignore late completions from prior session generations. Keep a local draft separate from server messages. For a lost reply, refresh history and explicitly retry only the same logical operation with its original UUID and the same normalized question, mode and authoritative ordered document snapshot. A duplicate in flight waits for settlement. A changed selection or reindexed document needs a fresh request UUID and visitor confirmation of scope. The server remains the replay authority. No automatic POST retry, widened scope or silent fallback. Retrieval remains the default. Generation controls may appear only under an explicitly approved deployment capability. Readiness or a configured provider diagnostic alone does not establish anonymous generation availability.

## API mapping

The visitor endpoints below are relative to `/api/v1`. Use same-origin application fetches with browser credentials. Send `X-DocMind-CSRF` for existing-session mutations. Keep read bodies empty.

| Feature | Contract and frontend behavior |
| --- | --- |
| Session | Bodyless GET/POST/DELETE `/session`, bodyless POST `/session/activity`. Use server expiry and transient CSRF JSON. New POST may return 201. Existing active POST requires CSRF and can return 200 without renewal. |
| Conversations | GET/POST `/session/conversations`, GET/PATCH/DELETE `/session/conversations/{id}`. Use opaque `after` and bounded `limit` for listing. Handle quota and foreign 404 safely. |
| History and selection | GET `.../{id}/messages?after=…&limit=…` follows `next_after` in sequence order. GET/PUT `.../{id}/documents` uses ordered `document_ids`. The PUT limit of 100 differs from query eligibility of 16 compatible READY documents and 16,384 indexed chunks. Validate cursor representation and stop on server terminal cursor or empty page. |
| Library | GET `/session/documents` returns a list using the last document ID for continuation. GET or DELETE `/session/documents/{id}` reads or deletes an owned record. DELETE returns 204 on success. GET `.../{id}/content` is an authenticated attachment for eligible documents. |
| Upload and indexing | POST `/session/documents/upload` returns a document. POST `/session/documents/upload-multi` returns ordered batch item results. POST `/session/documents/{id}/index` returns updated metadata after the indexing operation. Neither status polling nor upload success substitutes for indexing. |
| Chat | POST `/session/conversations/{id}/query/stream`, with `question` (1–2,000 characters after trimming), `request_id` and `mode`. Accept `start`, `response`, `complete`, `cancelled` and `error`. `provider_delivery: "native"` describes internal provider output. The app only receives the validated result and terminal event, along with the start frame where applicable. |
| Query metrics | GET `/session/conversations/{id}/query/metrics` with one `X-DocMind-Query-Id` header. Read on disclosure or after stream settlement. A pending 404 may justify one bounded retry while active. No persistent polling or renewal. |
| Readiness | GET `/health/ready` distinguishes service dependencies. Treat 404 from a resource endpoint as absent or unsupported in context. Default availability hints are deployment configuration, not guessed from readiness. |
| Research analytics | Browser GET `/api/v1/research/weekly?week=…` and `/api/v1/research/benchmarks`. The adapter forwards only those reads to the private socket. |

Use a typed request adapter around native Fetch, FormData, AbortController and Zod, with schemas reviewed against the enabled OpenAPI profile and actual SSE fixtures. Validate discriminated success/error payloads, cap requests and allowlist enums. Check status and content type before decoding. Handle safe API error envelopes, bare proxy 413/503 responses, malformed JSON and transport errors without rendering untrusted response text. Map known codes to UI messages. Apply retry policy per operation, rather than inheriting the legacy query client's blanket retry settings. Same-origin JSON, uploads and SSE can share credential policy without sharing response decoding. Ensure response and stream logs exclude content, IDs, headers and cookies.

**Citations.** Render supplied source, filename, one-based page and excerpt or retrieval passage as text. Source links open the inspector; the protected PDF download is a separate action. The attachment contract supplies neither an embedded PDF viewer nor byte-range seeking. Restored message rows can have fewer citation fields than live results. Use saved citation order and available metadata, with the authoritative message ID for React identity. Distances, ranks and excerpts appear only where provided by the verified contract. Never reconstruct a browser-only result from a guessed chunk or unsupported page mapping. Document text, answers, filenames and error details are untrusted. Prefer plain text and preserve formatting. If later approved, constrain Markdown to safe formatting and links, with HTML and remote images disabled.

## Research analytics boundary

The owner approved one login-free dashboard in R7.6 and removed the separate browser staff dashboard and identity gateway requirements. The existing Linux research API stays bound to its private mode-0600 Unix socket in a mode-0700 directory. Experiment creation, execution and deletion stay in the operator CLI.

The dashboard omits credentials and calls the adapter on the same HTTPS origin. The adapter is disabled by default. Local activation requires the exact HTTPS origin and a private socket owned by the service UID. The adapter checks Host, browser Origin and fetch metadata, and forwards two fixed GET requests. A closed response schema and release checks preserve suppression, approved benchmark provenance and public count and percentile ranges. The adapter limits time, bytes and concurrency. Public deployment requires separate authorization.

## Recovery, accessibility and dependencies

Persistent failures stay beside the affected control, with an explicit safe recovery. Separate shell, conversation and analytics render boundaries. Reset the affected boundary on a new session or route. The legacy error boundary renders raw error messages and logs the error object. Reuse its role only after adopting sanitized copy and safe telemetry. The UI specification documents landmarks, keyboard actions, responsive breakpoints, focus and live announcements.

| Dependency decision | Rationale |
| --- | --- |
| React, TypeScript, Vite, React Router, Tailwind | Existing compatible build, routing and design system. |
| TanStack Query and Zod | Server state with cancellation and bounded refetch, plus runtime contract validation. Keep ephemeral stream state in a reducer and session lifecycle in a focused provider. |
| Native Fetch, FormData, AbortController, dialog and disclosure | Existing SSE is POST, so native EventSource is unsuitable. Use browser primitives for structured forms and interaction where usable. Indeterminate upload state is sufficient unless approved browser-observed upload progress requires XMLHttpRequest. |
| Lucide and existing accessible primitive candidates | Established icons and local components. Label icon controls, verify focus and prefer native elements where the dormant component is inadequate. |
| Vitest, Testing Library and Playwright | Existing test stack covers schema/reducer, component and integrated HTTPS browser behavior. |
| No new dependency proposed | Plain text evidence and accessible tables cover V1. A charting or PDF viewer dependency would require a demonstrated gap, review of bundle size, accessibility, privacy and maintenance, and approval before installation. |

Test schema contracts and state transitions with Vitest and verify trusted HTTPS, cookies, ownership, uploads, SSE, metrics and analytics isolation with Playwright. Keep bounded disposable stores, deterministic provider fixtures and pinned local assets. The [R7.1 phase plan](R71-REPORT.md) records the original design. The [R7.6 report](R76-REPORT.md) records the approved revision.

Contract references in the repository include the [anonymous session API](anonymous-session-api.md), [query API](session-query.md), [runtime configuration](runtime-configuration.md), [R6.5 metrics contract](R65-REPORT.md), and current [session routes](../backend/app/api/v1/session.py), [document routes](../backend/app/api/v1/session_documents.py), [conversation routes](../backend/app/api/v1/session_conversations.py), [query routes](../backend/app/api/v1/session_query.py) and [dashboard schema](../backend/app/research/dashboard_contract.py).
