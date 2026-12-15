# R7 handoff from the research metrics checkpoint

This handoff describes the R6 contracts. Frontend implementation requires separate R7 approval. Production remains unfiltered Top-K = 4, the resource routes stay opt-in, and public release remains gated.

## Chat metrics

After a query stream closes, make a passive request in the same browser session.

```http
GET /api/v1/session/conversations/{conversationId}/query/metrics
X-DocMind-Query-Id: {originalQueryUuid}
```

Use the original query UUID and the authorized conversation. The protected browser cookie and trusted Origin policy apply. Prefer same-origin requests and keep the UUID in the header. The response uses `Cache-Control: no-store`. Keep these measurements in transient UI state and clear them when the session ends or the visitor changes. A read never renews expiry.

```json
{
  "version": 1,
  "mode": "retrieval",
  "status": "complete",
  "delivery": "complete",
  "retrieval_ms": 14.2,
  "evidence_retrieved": 4,
  "generation_ms": null,
  "prompt_tokens": null,
  "first_response_ms": 27.1,
  "end_to_end_ms": 29.8
}
```

The excerpt omits other optional fields. The schema includes indexing-independent query embedding, vector retrieval, context packing, generation, validation, provider first output, first ASGI result delivery, end-to-end duration, evidence counts, token provenance, terminal status and validation outcome. Duration units are milliseconds. Provider output can arrive before the first application result. Neither measurement represents browser rendering time.

- Render null as unavailable and retain numeric zero. For token usage, distinguish `estimated`, `exact_local` and `exact_provider`.
- Handle `complete`, `cancelled`, `failed` and `rejected` as distinct statuses. A successful insufficient-evidence outcome is a completed query with its own answer status. Preserve the existing SSE events and replay semantics.
- Handle 401 as expired or unauthorized. A 404 can mean the temporary record is pending, absent, evicted, or outside the authorized conversation. A bounded retry after stream closure can handle finalization lag. Avoid persistent polling and use the existing session lifecycle for expiry and renewal.
- Avoid writing metrics payloads, request UUIDs, visitor content and cookies to persistent browser storage or analytics. Keep accessibility labels and units explicit.

## Research dashboard

The main HTTP application has no dashboard routes. The local service exposes `GET /v1/metrics`, `GET /v1/benchmarks` and its OpenAPI schema through a private Linux Unix socket. A browser cannot connect to it directly. Any future staff-facing server component requires an approved staff boundary and private deployment. The public chat API, frontend proxy and anonymous session cookie must never bridge this socket to visitors. Experiment creation, execution and deletion stay in the local `research_benchmark` CLI.

The metrics endpoint accepts one of `latest`, `previous`, `two_weeks_back` and `three_weeks_back`. Each is a distinct sealed UTC week with a documented cutoff. Use only those presets. Avoid client-side rollups, complementary subtotals, CSV export of hidden fields or drill-down. The API provides recorded volumes, terminal and abstention rate intervals, admission, latency, token and evidence distributions. Volumes count operations. Rates carry numerator and denominator ranges. Histograms include sample ranges, bucket units and supported p50/p95 ranges. A null upper bound in a percentile means open-ended.

```json
{
  "metric": "query_failure",
  "status": "suppressed",
  "unit": "fraction",
  "numerator": null,
  "denominator": null,
  "fraction": null
}
```

- Treat `disabled`, `empty` and `unavailable` as separate storage states. A metric's `suppressed` status means withholding under the small-cohort policy, while `unavailable` means no supported measurement. Preserve count ranges and show a percentile range as a range. Do not substitute zero for hidden data or calculate an exact percentile from buckets.
- The benchmark API exposes the approved dataset and evaluator versions, V1, deterministic fixture methodology and aggregate metric values with denominators. Keep this panel separate from live operational metrics. Real-model answer quality remains unavailable. Independent blind human annotation and metric reconciliation remain mandatory for R8.

The separate filesystem quota must cover SQLite and its auxiliary files. Preserve the historical post-EOF Chromium discrepancy, resource API opt-in and the public-release gate. See [R6.5 contracts and response examples](R65-REPORT.md) and the [R6.6 checkpoint](R66-REPORT.md).
