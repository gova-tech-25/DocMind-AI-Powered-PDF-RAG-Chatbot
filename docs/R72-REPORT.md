# R7.2 — Anonymous session lifecycle and application shell

**Status** COMPLETE. The production React entry now renders the approved restore-first shell. The workspace includes a desktop document rail, a keyboard-accessible mobile drawer, a conversation workspace, session controls and route and error recovery. Documents and conversations currently render honest empty states.

## Lifecycle and privacy

| State | Server decision and frontend behavior |
| --- | --- |
| Checking | Restore via a bodyless, same-origin, no-store GET. Focus, tab resume and the apparent deadline trigger passive checks. |
| Ready | An initial 401 shows the welcome screen. A deliberate Start first checks for a cookie established by another tab, then sends at most one creation POST. |
| Active | Display the server deadline. Explicit Continue requests use the transient CSRF token and are coalesced for 60 seconds per tab. Refresh restores the same deadline. |
| Expired | A 401 after a known session removes the private workspace and replaces obsolete conversation URLs. Another session requires explicit Start. |
| Ended | Confirm the user's intent, then use a CSRF-protected DELETE. A verified 204 clears the private workspace. Peers recheck their cookies. |
| Unavailable or error | Present a sanitized retry state. An ambiguous mutation triggers a passive reconciliation. A network failure is distinct from server-confirmed expiry. |

The browser keeps the HttpOnly session cookie. The controller keeps CSRF in memory, excludes it from render snapshots and never sends it through cross-tab messages. Web Locks serialize same-origin session requests where supported. BroadcastChannel carries two fixed lifecycle signals. A peer change or deadline fences stale responses and schedules a fresh check. Identity changes remount the workspace. The legacy credential cleanup only removes the three retired account keys. Document and conversation data remain server-owned.

## Changed files

| Path | Change |
| --- | --- |
| [frontend/src/main.tsx](../frontend/src/main.tsx), [frontend/index.html](../frontend/index.html) | Production shell entry and page metadata. |
| [frontend/src/features/session](../frontend/src/features/session) | Cookie transport, bounded session controller, lifecycle hook and transport and state tests. |
| [frontend/src/features/workspace](../frontend/src/features/workspace) | Responsive layout, route handling, workspace placeholders, session controls, focus management and sanitized error boundary. |
| [frontend/e2e/anonymous-session.spec.ts](../frontend/e2e/anonymous-session.spec.ts) | Replaces the account-transition smoke test with production entry and session lifecycle coverage. |
| [PROJECT_STATE.md](../PROJECT_STATE.md), this report and `docs/assets/r72-*.png` | Milestone record and screenshots. |

## Verification

| Fresh check | Result |
| --- | --- |
| `npm run test:unit -- --pool=forks --poolOptions.forks.singleFork` | **20/20**. Six transport checks, ten session controller checks and four existing SSE decoder checks. |
| `npm run typecheck`, `npm run build`, `npm run lint` | Passed. Lint reported four existing React Fast Refresh warnings. |
| `npm run test:e2e -- --workers=1 --timeout=20000` against Vite preview | **8/8 Chromium**. Covers the production entry, explicit start, repeat clicks, refresh, passive deadline, outage recovery, cross-tab termination, mobile keyboard focus and unknown routes. The initial development-server run had one failure caused by Vite's hot-reload WebSocket. The production assertion was kept intact. |
| Built shell over pinned HTTPS to nginx and real Uvicorn/SQLite | **6/6 scenario groups**. Verified cross-tab single bootstrap, one-hour inactivity and passive refresh, secure cookie attributes, foreign Origin and missing CSRF rejection, deliberate renewal, authoritative expiry, termination, mobile focus and outage recovery. A disposable server clock advanced time while keeping the one-hour policy. Model warm-up was disabled in the fixture. |

The 752 backend tests, 10 Chromium SSE cases and six OpenAPI profiles are inherited from R6.6. Four inherited frontend unit cases were rerun in the fresh unit total. Backend production code and contracts were outside this phase. The live fixture used an internal network and temporary stores. Owned Docker resources, the disposable TLS key and its certificate were removed. Host cleanup policy blocked broader deletion. Fixture scripts, public TLS material and test artifacts remain under `%TEMP%/docmind-r72-verification`, with the first Vite run's ignored failure artifacts under `frontend/test-results`. Git stayed on `v1-anonymous` at `ce1ed3e5b4af38951420d4dea76d363f5e32ee0e` with no staged changes. The excluded, untracked `backend/requirements-relaxed.txt` matches its original SHA-256. Historical storage was outside the fixture mounts.

## Screenshots

[Desktop workspace, 1440 × 900](assets/r72-desktop.png) · [Mobile workspace, 390 × 844](assets/r72-mobile.png)

## Limitations and R7.3 readiness

An initial 401 cannot identify why a prior browser session ended. Tabs without Web Locks fall back to per-tab single-flight and passive reconciliation. Strict simultaneous bootstrap serialization was verified in Web Locks-capable Chromium. Tabs without BroadcastChannel reconcile on resume or deadline. Browser accessibility evidence covers keyboard and focus behavior in Chromium. Broader browser and assistive-technology validation belongs to integrated verification.

R7.3 can build on the session-scoped workspace and terminal reset boundary once authorized. Its scope is owner-scoped PDF upload, processing, selection and deletion against privately enabled routes. Chat, per-query metrics and staff analytics follow their own phase gates. Top-K remains 4, resource APIs remain opt-in, and the private analytics socket remains private. Paid API usage and model downloads were zero. The historical Chromium cancellation discrepancy, separate research filesystem quota, unverified real-model quality and public-release restrictions remain open. Independent blind human validation remains mandatory for R8.
