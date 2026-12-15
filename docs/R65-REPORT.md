# R6.5 metrics APIs and dashboard data contracts

**R6.5 COMPLETE.** The chat and private research dashboard now have versioned API contracts. The checkpoint remains `v1-anonymous` at `13f9c0d59507c1eaf82be1704546948498408033`. Dashboard rendering is deferred.

## Endpoint inventory and R7 integration

| Interface | Access and response |
| --- | --- |
| `GET /api/v1/session/conversations/{identifier}/query/metrics` | Existing anonymous session cookie and conversation ownership. Send the original query UUID in `X-DocMind-Query-Id`. Returns one temporary `SessionQueryMetrics` v1 object. |
| `GET /v1/metrics?week=latest` | Separate private Unix-socket server. Returns one `WeeklyMetrics` v1 object with volumes, rates, and bounded distributions. |
| `GET /v1/benchmarks` | Same private socket. Returns one `DashboardBenchmarks` v1 object for the latest complete, registered V1 result of each approved profile. |
| `GET /openapi.json` on the socket | Versioned schemas for both private endpoints. The main app does not mount them. |
| `python -m research_benchmark` | Existing operator CLI for experiment execution, provenance, deletion and full aggregate result inspection. No HTTP management route is exposed. |

The existing session cookie, transport and exact Origin checks apply. A valid active session in another conversation receives 404. Expired or unauthorized callers receive 401. Passive reads do not extend inactivity, reorder the cache, send a new cookie, or write research observations. Duplicate query headers and arbitrary query strings are rejected. The query header is allowed only on the existing trusted session CORS surface when the query API is enabled. It keeps request UUIDs out of the metrics URL. Responses are `Cache-Control: no-store`.

After the SSE request closes, send a GET using the original query UUID and the same browser session. The SSE wire payload and event order are unchanged. The read may return 404 if delivery has not finalized yet, the record has expired or been evicted, or the process restarted. A replay does not overwrite original measurements. The in-memory cache holds up to 32 terminal records per owner and 1,024 overall. Records are eligible for at most one hour after insertion and the existing session inactivity boundary provides the authorization limit. Session termination clears cached records, and the terminal projection has no persistent store. There are no visitor identifiers or text in the response.

Example successful temporary response (excerpt)

```json
{
  "version": 1,
  "mode": "generation",
  "status": "complete",
  "delivery": "complete",
  "answer_status": "answered",
  "retrieval_ms": 12.5,
  "context_ms": 1.2,
  "generation_ms": 45.8,
  "provider_first_output_ms": 32.4,
  "provider_delivery": "native",
  "first_response_ms": 68.1,
  "end_to_end_ms": 70.4,
  "evidence_retrieved": 4,
  "evidence_in_prompt": 3,
  "prompt_tokens": {"count": 1024, "method": "estimated"},
  "output_tokens": {"count": 78, "method": "estimated"}
}
```

All duration fields use milliseconds. An unavailable field is null. A measured zero is numeric zero. A completed stream with an answer status such as `insufficient_evidence` is a valid completed transport. Query failures, cancellations and rejections remain separate terminal statuses. Research persistence is optional for these temporary measurements.

## Private access and aggregate release

Provision a separate Linux socket directory owned by the service account with mode `0700`. Use a dedicated private research volume, with `RESEARCH_METRICS_ROOT` set to its absolute path. The launcher creates a mode `0600` socket and passes a process-local capability exclusively through its bound Unix listener. Direct HTTP/TCP requests and forged forwarding headers cannot grant access. The operator CLI keeps raw experiment provenance and writes at the filesystem boundary. Any R7 staff-facing broker must use an existing approved staff access boundary and remain on private ingress.

```sh
cd backend
python -m app.research.dashboard --socket-dir /path/to/private/socket-dir
curl --unix-socket /path/to/private/socket-dir/metrics.sock 'http://localhost/v1/metrics?week=latest'
curl --unix-socket /path/to/private/socket-dir/metrics.sock 'http://localhost/v1/benchmarks'
```

- Supported windows are `latest`, `previous`, `two_weeks_back` and `three_weeks_back`. These are distinct Monday–Sunday UTC weeks. A week can be released after its final day is sealed, following the existing one-day grace period. Responses include the week bounds and UTC calendar cutoff. The SQLite watermark and read transaction select only sealed days. Exact event and run timestamps stay private.
- Metrics use fixed dimensions. The latency, evidence and rejection histograms combine cohorts into supported views. Prompt and output tokens distinguish estimated, exact local and exact provider measurements without an overall complementary token total. No arbitrary filters, moving windows, raw modes, or additional sums are accepted.
- The minimum cohort is 20 operations. A positive cell below 20 suppresses its complete release partition and associated totals or rates. Token-method families suppress together. Positive counts are expressed as inclusive ranges in increments of 20 per bucket, and rendered totals derive only from those ranges. Zero-valued bins may appear in supported partitions. There is no exact small-cohort total. A published rate requires at least 20 measured observations on each side. No data produces `unavailable`; withheld data produces `suppressed`.
- Query, upload and index volumes describe recorded attempts. Query completion includes completed fresh turns and replay deliveries. Failure and cancellation are divided by recorded terminal query attempts. Abstention uses `insufficient_evidence` over completed, validated generation answer statuses. Initial admission rejection uses matched initial decisions. Downstream resource rejections are a separate distribution by fixed reason. These measurements convey neither semantic accuracy nor distinct visitor counts.
- Latency p50 and p95 show ranges of possible buckets derived from published count ranges. Bucket upper bounds are exclusive, and an open upper bound is null. No interpolation or point estimates are used. Missing sample support is separated from numeric bins. Availability reflects recorded observations and research outages can reduce coverage.
- Benchmark output exposes approved profile names, dataset versions, V1 and evaluator versions, method, split, metric, unit, value and denominator. It omits identifiers, exact timestamps, raw evaluator artifacts, Git, environment, document metadata and digests. Real-model correctness remains explicitly unavailable. AI-assisted review remains distinct from mandatory R8 independent blind human validation.

Example supported histogram (excerpt)

```json
{
  "metric": "query_elapsed",
  "dimension": "all",
  "unit": "milliseconds",
  "status": "available",
  "samples": {"lower": 100, "upper": 138},
  "unavailable_samples": {"lower": 0, "upper": 0},
  "p50": {"lower": 50, "upper": 100},
  "p95": {"lower": 100, "upper": 250}
}
```

## Read isolation and limits

The dashboard uses short read-only SQLite transactions and two off-event-loop reader slots. Saturation returns typed unavailable without waiting for a worker. Lock waits are bounded at 25 ms and SQLite work uses a 75 ms progress deadline. A read does not acquire the writer lease, mutate rows, initialize storage or alter retention. Absent configuration reports `disabled`, an empty store or week `empty`, and a locked or invalid store `unavailable`. Date ranges, grouped rows, result rows, dimensions and payload shapes are capped. The dashboard has no socket exposure through the public app or nginx configuration.

The approved retention stays at one hour of visitor inactivity, 30 days of sanitized events, 365 days of operational aggregates, and indefinite approved experiments subject to bounded storage and operator deletion. Weekly releases derive from retained sealed cells without creating a second copy. Research still needs a separate filesystem quota for the database, rollback journal and auxiliary files.

## Verification and R6.6 readiness

- Python 3.13.18 and `pip check` passed. The focused backend runs passed 100 and 14 tests. The single full run passed **752/752 with zero skips** and 12 existing warnings. The final eight dashboard checks cover integer percentile bounds, complementary suppression, forged-header denial, locked and missing storage, bounded reader saturation and benchmark field validation.
- **10/10 Chromium SSE scenarios passed** through private HTTPS. The trusted-browser scenario fetched the owner metrics with the original UUID header, verified `no-store`, and confirmed unchanged SSE completion. The six public OpenAPI profiles match the saved contracts except the one new metrics path and its schemas in the query-enabled profile (16 to 17 routes). The private OpenAPI enumerates only the two metrics endpoints.
- The initial real-socket check exposed transport metadata that differed from the simulated ASGI connection. The launcher now grants a scope capability through the bound Unix listener and cleans up its socket on graceful shutdown. Both corrections were verified on a real listener and with simulated public and forwarded requests.
- The final private UDS benchmark served 80 sequential synthetic requests over 2,940 daily aggregate cells. Median latency was **15.85 ms**, p95 was **20.36 ms**, and the maximum response was **28,149 bytes**. These fixture measurements do not establish production capacity.
- Eighty authenticated in-process chat metrics reads took **7.66 ms median** and **10.68 ms p95**, with a **404-byte** maximum response and unchanged inactivity expiry. Both workloads used disposable Linux storage and no inference calls. Evidence is preserved under `%TEMP%/docmind-r65-verification/reports/`.

R6.6 can verify these contracts and their milestone boundaries after approval. The unresolved Chromium cancellation discrepancy, public-release restrictions, zero-paid-API policy, resource API opt-in and R8 validation requirement remain in effect. The R6.3 source-only snapshot remains documented and no cleanup-policy bypass was attempted. Production retrieval remains unfiltered Top-K = 4.
