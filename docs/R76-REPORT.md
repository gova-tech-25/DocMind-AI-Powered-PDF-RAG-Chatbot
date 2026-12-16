# R7.6 — Anonymous research analytics

The owner approved one login-free dashboard and removed the separate browser staff dashboard and identity gateway requirements. The dashboard sits at `/analytics` beside the existing anonymous workspace. Its requests omit browser credentials and do not load or renew a visitor session.

```mermaid
flowchart LR
    Browser["Anonymous dashboard"] --> Adapter["Opt-in HTTPS read adapter"]
    Adapter --> UDS["Two approved reads on the private Unix socket"]
    UDS --> DB["Research SQLite"]
    CLI["Local operator CLI"] --> DB
```

## Adapter and release boundary

| Public-safe read | Validation and release |
| --- | --- |
| `GET /api/v1/research/weekly?week=…` | Exactly one of four sealed UTC week presets. The response carries version, storage state, the UTC week and cutoff, fixed operation volumes and rates, and approved latency, evidence, token-method and admission distributions. |
| `GET /api/v1/research/benchmarks` | A parameter-free read. Only registered profile labels, dataset and evaluator versions, pipeline and method, approved metric keys, split, K, stratum, value, units, denominator and coverage can be released. |

The two GET routes are absent by default. Authorized local activation sets `RESEARCH_ANALYTICS_ENABLED=true`, an exact HTTPS `RESEARCH_ANALYTICS_ORIGIN`, and an absolute `RESEARCH_ANALYTICS_SOCKET` ending in `metrics.sock`. The socket and its parent must be service-owned Linux entries with modes `0600` and `0700`. Serve the frontend and adapter on that origin through the existing trusted HTTPS ingress. Host, Origin and fetch metadata checks run before the adapter uses the socket. The adapter forwards only fixed paths and parameters, without client headers or cookies. The private API and experiment management CLI stay at their existing boundaries.

The adapter admits two concurrent reads without waiting in a queue. It uses a 750 ms request deadline and a 64 KiB body cap, rejects upstream redirects and compressed bodies, and sends no-store responses. Socket failures, invalid releases and saturation return a safe unavailable response. Operational and benchmark requests remain independent of chat requests.

At the browser boundary the closed schemas and release validation reject extra fields, out-of-vocabulary bins, malformed count ranges and withheld partitions carrying values. Token-method suppression is checked across each family. Queries expose no arbitrary dates, filters, raw rows, experiment mutations or complementary rollups. The trend verifies that published weeks are distinct before using them. No exact percentile is inferred from bucket counts. The retention policy stays at one hour of anonymous inactivity, 30 days for sanitized research events, 365 days for aggregates and operator-controlled retention for approved experiments.

## Dashboard measurement and provenance

| Surface | Display |
| --- | --- |
| Operational overview | Fixed count ranges for query, upload and indexing attempts. Median end-to-end latency is a bucket-based interval. Query completion, cancellation and failure carry their rate intervals and corresponding numerator and denominator ranges. The overview also identifies V1 and counts the released approved profiles. |
| Retrieval | Embedding, retrieval and context preparation distributions in milliseconds. Retrieved and included chunk distributions have operation-count ranges. The approved operational API does not publish omitted chunks or a retention rate. Those are shown as unsupported. Controlled evidence retention is reported when an approved profile supplies it. |
| Generation and reliability | Generation and validation latency, first provider output, first server SSE response and end-to-end latency retain their separate boundaries. Input and output token methods remain separate. Abstention uses completed validated answer statuses. Admission rejection reasons and the initial admission rate follow their own denominators. Separate document-processing failure counts are unsupported. |
| Controlled quality | Precision, Recall, MRR, nDCG, Hit Rate, evidence coverage and applicable grounding or citation results show fixture method, dataset/evaluator version, evaluation split and denominator. These results come from approved labelled or authored fixtures. |
| Comparison | V1 uses MiniLM, Chroma and unfiltered production Top-K = 4. V2 has no released measurements. A future comparison requires the same approved profile, dataset, evaluator, method, split, K, stratum, units and denominator. No difference or improvement is fabricated. |

The interface distinguishes zero, unsupported, suppression, empty data, disabled storage, disabled adapter and service failure. Tables provide text equivalents for the CSS charts. Latency bucket upper bounds are exclusive and open upper bounds retain a plus sign. AI-assisted annotation provenance is explicit. Independent blind human validation remains mandatory for R8. Deterministic grounding checks leave real-model semantic answer quality unverified.

## Changed files

| Paths | Change |
| --- | --- |
| [Adapter](../backend/app/research/analytics_adapter.py), [release boundary](../backend/app/research/analytics_release.py), [config](../backend/app/config.py), [app](../backend/app/main.py) | Default-off configuration, fixed routes, Unix-socket transport, typed release validation and resource limits. |
| [Dashboard](../frontend/src/features/analytics), [workspace entry](../frontend/src/features/workspace/anonymous-app.tsx) | Session-independent route, navigation, released statistics, week trends, benchmark tables and comparison. |
| [Backend tests](../backend/tests/test_analytics_adapter.py), [Chromium tests](../frontend/e2e/research-analytics.spec.ts) | Privacy, limits, API profiles, dashboard states and keyboard/mobile checks. |
| [R7 architecture](R7-FRONTEND-ARCHITECTURE.md), [UI specification](R7-UI-SPECIFICATION.md), [handoff](R7-HANDOFF.md), [project state](../PROJECT_STATE.md), this report and `docs/assets/r76-*.png` | Owner decision, verification and screenshots. |

## Verification and closure

R7.6 is complete. Verification used synthetic weekly records and the approved frozen R5.1 benchmark. The trusted HTTPS stack used an actual Unix socket, SQLite, the existing local MiniLM cache and deterministic generation for the affected chat flow. No paid calls or model downloads were made.

| Check | Fresh result |
| --- | --- |
| Backend, Python 3.13.18 | 767 passed, zero skipped. The full run preceded the explicit stream-iterator close and the final oversized-response case. The subsequent focused run passed all 22 cases, including 14 adapter and eight existing dashboard tests. The mocked oversized-response test emitted an HTTPX async-generator warning while checking the rejection. `pip check` passed. |
| API contracts | Six OpenAPI profiles preserved existing routes and schemas with the adapter off. Enabling it added exactly two GET routes in every profile. The three approved frozen benchmark manifests validated. |
| Frontend | 56 unit tests passed. Type checking, production build and lint passed with four existing lint warnings and two dependency annotation warnings during bundling. |
| Production Chromium | The combined run passed all 23 existing cases and one new case. Two new cases initially matched the same score in both the summary and the collapsed table. Scoping assertions to the summary made the targeted rerun pass all three dashboard cases. |
| Live trusted HTTPS | All five groups passed. They covered fixed week presets, frozen scores and denominators, cohort and token-family suppression, Host and Origin checks, bounded reads, desktop and mobile layout, socket failure during PDF indexing and SSE chat, and passive reads with research storage disabled. |

The HTTPS harness initially competed for the two read slots during page load. It now waits for the dashboard to finish loading before measuring. Real mobile testing found horizontal page overflow with the full benchmark table open. The chart layout now confines wide tables to their keyboard-scrollable regions, verified at 390 px. The disabled-storage probe required waiting for the disposable Unix-socket subprocess to finish restarting. Adapter limits stayed unchanged.

These figures describe 20 sequential HTTPS reads per endpoint on the disposable stack. The 12-request burst returned four HTTP 200 responses and eight HTTP 503 responses while the two-request concurrency limit was active.

| Endpoint | Median | p95 | Largest body |
| --- | ---: | ---: | ---: |
| Weekly aggregates | 56.2 ms | 71.0 ms | 17,789 bytes |
| Approved benchmarks | 49.6 ms | 53.7 ms | 9,383 bytes |

The previous R7.5 verification recorded 754 backend tests, 53 frontend units, 23 production Chromium cases and five live metrics scenario groups. The counts above are fresh. Historical Chromium cancellation evidence and real-model quality limitations are carried forward.

[Desktop screenshot](assets/r76-desktop.png) · [Mobile screenshot](assets/r76-mobile.png)

Sanitized command evidence is under `%TEMP%/docmind-r76-verification/reports/`. The disposable containers and internal network were removed. The phase-owned container, network, volume and image inventories are empty. The disposable TLS key and serving certificate are absent, and the local frontend preview was stopped. Historical stores were outside the verification writes.

Branch `v1-anonymous` remains at `ce1ed3e5b4af38951420d4dea76d363f5e32ee0e`. The index is empty and `git diff --check` passed. `backend/requirements-relaxed.txt` remains untracked with its original SHA-256. The existing R7 working tree remains unstaged.

## R7.7 readiness and limits

R7.7 awaits explicit approval. Preserve local-only adapter activation, resource API opt-in, the private Unix socket and operator CLI, the separate research filesystem quota, historical storage and frozen comparison evidence. The historical Chromium post-EOF cancellation discrepancy and public-release restrictions remain open. The local latency observations describe the disposable test workload.
