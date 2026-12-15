# R6.1 research metrics specification and privacy architecture

**R6.1 COMPLETE.** The owner approved the architecture, privacy boundaries and retention below. Collection remains off by default. R6.1 defines the design from `v1-anonymous` at `13f9c0d59507c1eaf82be1704546948498408033`; persistence is addressed separately in R6.2.

## Architecture

```mermaid
flowchart LR
    Request["Authorized anonymous operation"] --> Temporary["Temporary query or document state"]
    Temporary --> Visitor["Current visitor, owner-scoped only"]
    Temporary --> Project["Typed allowlist projection"]
    Project --> Queue["Bounded in-memory queue"]
    Queue --> Writer["Single research writer"]
    Writer --> Events["Research SQLite, sanitized events"]
    Events --> Rollup["Closed UTC day rollups"]
    Rollup --> Dashboard["Suppressed, staff-only statistics"]
    Fixtures["Approved synthetic or public fixtures"] --> Evaluator["Offline evaluation runner"]
    Evaluator --> Runs["Research SQLite, separate experiment tables"]
    Runs --> Review["Approved experiment results"]
    Expire["Session expiry or revocation"] --> Cleanup["Existing session storage cleanup"]
```

| Data class | Storage and visibility |
| --- | --- |
| Temporary per-query metrics | Measure in request-local memory. If approved in R6.3, an owner-scoped projection may be served with the active query or retained with its temporary turn under current cleanup and revocation rules. Replay may show the original temporary measurement as such. Existing authorization fences apply. |
| Persistent operational observations | Independent SQLite file with its own private absolute Linux directory, volume, lease, connection, writer, migrations and backup policy. Keep outside the workspace, synchronized folders, served paths and all temporary, PDF, vector and historical roots. Use application-owned permissions (directory 0700 and database/sidecars 0600). |
| Controlled experiment results | Same research database in isolated tables, with a separate offline import contract and curated access. Only registered public or synthetic fixtures and approved configurations. Detailed approved labels, ranked lists and fixture artifacts stay in versioned offline evidence. Store manifests and result summaries in the research database. |
| Dashboard statistics | Fixed, suppressed aggregate views. A dashboard reads approved aggregates and curated experiment results through distinct allowlisted interfaces. It has no raw-event, session-store or arbitrary SQL access. |

The research component receives bounded scalar projections only. It has no session foreign keys, identifiers, shared transactions, SQLite `ATTACH`, reads from temporary stores, or session cleanup callbacks. Session expiry or revocation therefore leaves authorized research aggregates intact. The event ledger lacks the content, timestamps and join keys needed to reconstruct an expired session. Coarse release controls limit side information, but cannot guarantee anonymity against every auxiliary dataset.

```mermaid
sequenceDiagram
    participant R as RAG operation
    participant P as Local measurement projection
    participant Q as Bounded queue
    participant W as Research writer
    participant D as Research SQLite
    R->>P: Terminal observation and completed phase durations
    P->>Q: Try enqueue allowlisted buckets with independent IDs
    P-->>R: Return immediately
    R-->>R: Existing response, persistence and cancellation semantics
    W->>Q: Take bounded batch
    W->>D: Insert and roll up counters in a transaction
    Note over W,D: Storage failures are isolated from RAG
```

## Measurement contract

Use `time.monotonic_ns()` or one equivalent monotonic clock for both endpoints. Convert differences to milliseconds before bucketing. Never subtract clocks across processes. Time parser supervision in the parent. Read UTC separately at finalization and persist only the UTC calendar day. Controlled runs may retain UTC start time to minute resolution and exact measured durations. A backwards wall-clock step never changes a duration or reopens a sealed live day.

Temporary measurements may use exact scalar values. Live persistence accepts fixed integer bucket IDs or typed finite categories. A measured zero is valid. Missing, skipped, inapplicable or unfinished work has no numeric value. Applicable unavailable observations use a separate availability bucket. A successful empty retrieval measures zero evidence; a failed retrieval has unavailable evidence. A lower-bound observation caused by interruption is never included in a completed-phase latency distribution. Completed phases may be measured even when a later phase fails. The metric registry fixes units, applicable modes, eligible denominators and bounds per version.

| Metric | Unit and type | Collection boundary and availability | Aggregate |
| --- | --- | --- | --- |
| `index.parse_ms` | ms, duration | Parent immediately before isolated extraction dispatch to validated extraction return, including IPC. After parser admission. | H |
| `index.chunk_ms` | ms, duration | Chunking callable entry to successful bounded chunk list. Excludes worker scheduling and parsing. | H |
| `index.embed_ms` | ms, duration | Sum of bounded encoder callable times for document batches, excluding permit wait and writes. Available when all required embedding work completes. | H |
| `index.publish_ms` | ms, duration | After chunking, from index preparation through verified vector publication and fenced READY commit. Includes embedding and any intervening waiting. Unavailable without READY. | H |
| `index.e2e_ms` | ms, duration | Recognized index attempt entering application admission to terminal server outcome, covering permit waits and cleanup on the request path. | H |
| `query.embed_ms` | ms, duration | Encoder invocation to validated query vector, after embedding admission. Fresh executions only. | H |
| `query.retrieve_ms` | ms, duration | Selected-document probe entry to validated, ranked Top-K evidence. Includes Chroma and rank checks, excludes query encoding. Fresh executions only. | H |
| `query.context_ms` | ms, duration | Context preparation callable entry to packed prompt return with final whole-passage selection. Generation with evidence only. | H |
| `query.evidence_retrieved_count`, `query.evidence_in_prompt_count` | chunks, integer 0–4 | Ranked legal evidence count after selection, and packed passage count after budgeting, respectively. Prompt metric unavailable when there is no packed prompt. | H, exact bins 0–4 |
| `query.evidence_kept_ratio` | fraction, bounded observation | Packed whole passages divided by pre-budget ranked count, computed inside the request from the same execution. Available when both counts exist and ranked count is positive. This measures retention, regardless of relevance. | H, fraction bins; no reconstructed joins |
| `query.generation_ms` | ms, duration | First entry to provider invocation until provider output closes successfully. Excludes context packing and later grounding validation. Provider-reported token counts are a separate measurement. | H |
| `query.provider_first_nonempty_ms` | ms, duration | Provider invocation to first non-whitespace piece observed by the application. Buffered providers may expose only their returned output. An empty stream yields unavailable. | H, native and buffered observations separate |
| `query.first_response_ms` | ms, duration | From application query admission entry to first nonempty result frame accepted by ASGI send. Excludes SSE start/keepalive. Present only if a result is sent. This is server emission timing. | H |
| `query.e2e_ms` | ms, duration | Same admission start to terminal SSE send completion or observed terminal rejection, cancellation or server failure. For disconnects, stop at observed disconnect/termination and record delivery outcome separately. Excludes browser receipt and remaining native drain. | H |
| `query.prompt_tokens`, `query.output_tokens` | tokens, nonnegative integer | Prompt actually prepared for invocation; output actually returned by the provider, before quote selection/rendering, when count is supported. Label source as `exact_local`, `exact_provider` or `estimated`. Exact local requires a matching model tokenizer and prompt framing. Exact provider requires authoritative matching-scope counts. If no count is exposed, use unavailable or an explicitly estimated measurement. Output reserve is configuration, not usage. | H, method series never merged |
| `operation.outcome`, `query.delivery` | enum, count | One outcome per applicable attempt (`complete`, `cancelled`, `failed`, `rejected`, or `replayed`). Query delivery separately classifies complete ASGI send, disconnect, or send failure. Failure/cancellation classes may use only a closed, approved mapping. | C |
| `query.turn_commit` | enum, count | One observation for fresh query executions at terminal classification. The writer encodes committed, no commit, or unknown if commit acknowledgement was ambiguous. Replay never counts as a new commit. | C |
| `query.answer_status` | enum, count | Validated structured response status such as answered, partial, conflict, clarification, or insufficient evidence, attributed to fresh completed turns only. A provider error is a failure, and retrieval-only empty evidence is a separate allowed retrieval outcome. | C |
| `admission.decision`, `admission.rejection` | enum, count | One initial route-level admission decision for each recognized attempt in the registered measured population. Record the first authoritative rejection once (including downstream admission failures), before body parse when applicable. Fixed stage family and reason (`capacity`, `wait_timeout` only if distinguishable, `quota`, `disk_headroom`, or `other` as defined). Never infer admission from a bare HTTP 503. | C; route-level rate uses matching decision population. Stage counts are not stage rates without stage-specific denominators. |
| `metrics.delivery_loss` | count, integer | Fixed reasons for invalid projection, full queue, expired/sealed source day, unavailable writer, or shutdown deadline. Counts reflect known drops. Abrupt process death can lose unflushed counts. | C, direct health-counter rollup once storage recovers |

**H** means fixed-bin histogram with recorded numeric and unavailable counts. Report p50/p95 as containing intervals (including open-ended overflow), never invented point values or means from bucket midpoints. **C** means counted categories with an explicit eligible denominator wherever a rate is released. Proposed duration edges in ms are `0, 1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 15000, 60000`, with half-open ranges and overflow. Proposed token bins are `0`, `1–127`, `128–511`, `512–1023`, `1024–2047`, `2048–4095`, `4096–8191`, and `8192+`. Evidence retention bins are zero, `(0,.25]`, `(.25,.5]`, `(.5,.75]`, `(.75,1)`, and one. No raw minima, maxima, high-resolution timestamps, exact token counts or arbitrary dimensions in live storage.

Every accepted application query attempt has one terminal outcome. Count successful replay separately, with fresh retrieval, provider and budget stages inapplicable. Capture persistence success and delivery outcome independently because a committed turn can precede a failed terminal send. A repeated client attempt is a new attempt, even if its business operation replays. Count one observation per metric and applicable attempt, with no persistent link between observations. An index retry is a new attempt. Count one admission observation per rejected attempt, and one authoritative terminal metric per attempt. Requests blocked by nginx, malformed traffic that never reaches the selected application boundary, and lost operations during process death are outside the measured population. Comparisons must show coverage and delivery health. Avoid labeling operational cancellation or abstention rates as answer accuracy.

Existing seams are [index extraction, chunking, upsert and READY publication](../backend/app/sessions/vector_index.py), [query admission, replay, evidence and persistence](../backend/app/sessions/query.py), [SSE send/disconnect](../backend/app/api/v1/session_query.py), [budget accounting](../backend/app/services/context_budget.py), [provider streaming](../backend/app/services/llm_service.py), and [resource admission](../backend/app/core/resource_admission.py). Current instrumentation is out of scope. `probe` uses the owner-selected snapshot. The production dense baseline stays unfiltered Top-K = 4.

### Controlled quality metrics

| Metric | Definition and denominator |
| --- | --- |
| `precision_at_k`, `recall_at_k` | Binary relevant retrieved / K (unfilled ranks count as misses for a fixed-K contract), and unique relevant retrieved / all labelled relevant items. Use approved judgement granularity (document, page or chunk). For partially judged pools, report coverage and the registered unjudged policy. Recall is unavailable when there are no labelled relevant items. |
| `hit_rate_at_k`, `mrr_at_k` | Fraction of eligible answerable questions with a relevant result in first K and mean reciprocal rank of first relevant hit, using 0 for a miss. |
| `ndcg_at_k` | Discounted gain over ideal discounted gain at same K, using registered grades and gain function such as `2^grade − 1` with `log2(rank+1)` discount. Unavailable for zero ideal gain. |
| `answer_correctness`, `supported_claim_rate`, `abstention_accuracy`, `false_abstention_rate` | Rubric score per labelled query, supported atomic claims / assessed factual claims, correct abstention decisions / labelled answerability decisions, and abstentions / answerable queries. Score partial answers, conflict and ambiguity as registered strata. Return unavailable with zero denominator. |
| `citation_validity`, `citation_completeness` | Valid, correctly attributed cited references / references emitted, and externally judged citation-required claims with sufficient supporting citations / all assessed citation-required claims. Evaluate supplied evidence and page references. Structural validity and semantic support are reported separately. |

Store metric version, K where relevant, split, denominator, coverage and eligibility alongside each result. Macro-average retrieval per question by default. Score answerable and no-evidence strata separately, with abstention/false-acceptance metrics for the latter. Use the exact original scorer protocol when reproducing a frozen study whose conventions differ and label comparison eligibility explicitly. Rank from retriever output before budgeting, independently of generated citations. Report context retention separately. Annotator and judge method, uncertainty protocol, deterministic fixture vs real model, configuration and coverage belong in the run manifest. No ground-truth metrics for unlabelled visitors. Preserve R5.2 AI-assisted provenance. Independent blind human annotations and frozen-cutoff reconciliation remain mandatory at R8. Real-model answer quality remains unverified.

## Proposed schema and persistent allowlist

Use SQLite STRICT tables with bounded `CHECK` constraints and a versioned registry of allowed combinations. Composite identities use `WITHOUT ROWID` where applicable to avoid an insertion-order row ID. Each live observation contains **only** the event attributes below. Generate an independent cryptographically random UUIDv4 per observation. It is reused only when retrying that observation's write. No shared event, session or operation identifiers.

| Table and key | Permitted attributes |
| --- | --- |
| `research_meta`, singleton | Schema version, live contract version, installed migration numbers, last sealed UTC day. |
| `operational_event`, `event_id` | UUIDv4, UTC day, contract version, fixed metric ID, at most one registered cohort value, bucket/category ID including unavailable where applicable. Partition lookup index on day for sealing and expiry. |
| `operational_daily_cell`, `day + contract + metric + cohort + bucket` | Key fields and bounded nonnegative count. No samples or per-attempt link. Loss and delivery-health counters use their own fixed metric keys. |
| `health_flush_receipt`, singleton | Last independent random health batch ID and its UTC day. Update in the same transaction as the health counters. One in-flight batch prevents a receipt from being replaced before its acknowledgement. Remove on expiry. |
| `experiment_run`, `run_id` | Random run ID, schema/scorer version, approved dataset and judged split registry keys and revisions, public/synthetic provenance, labels and protocol version, V1/V2 experimental configuration ID, approved code and model revisions, minute UTC start, seed/repetition, approved runtime profile, result/manifest digests for **approved benchmark artifacts only**, and controlled run outcome. |
| `experiment_config`, `config_id` | Registry references for embedding/model/tokenizer revisions, approved generation profile or none, document fixture pipeline, chunking size/overlap, distance metric/normalization, K, threshold and dedup/refill settings, context and output budgets, precision and timing protocol. Closed numeric ranges and enums. |
| `experiment_result`, `run_id + metric + split + k + stratum` | Allowlisted metric, split, optional registered K/stratum encoded by fixed applicable values, finite numeric value or unavailable, denominator, judged coverage, optional bounded confidence interval, and approved evaluation method enum. A run may link to its experiment configuration only, never to live records. |

Deploy versioned enum/bucket definitions as reviewed code or read-only registry data, with constraints at projection and write boundaries. Reject unexpected keys, strings, non-finite values and disallowed combinations. No extensible JSON bags or copying request objects into the queue. Benchmark ingestion validates a curated manifest, a pinned fixture artifact digest, provenance and rights, and reviewed registry keys. Operational event data is never relabelled as benchmark input. V1 and future V2 can be compared through frozen split/label/scorer versions and matched configurations with separate run IDs. R6 implements no V2 changes.

**Prohibited across research storage, queues, metrics logs, exports and backups** visitor queries and answers, document text, filenames, visitor document hashes, embeddings, citations pointing to visitor resources, distances tied to visitor results, session tokens, reusable or pseudonymous visitor identifiers, session/conversation/document/request IDs and fingerprints, IP addresses, user agents, paths or URLs, request headers, credentials, free-form labels, stack traces and unsanitized errors. Never hash a visitor attribute to turn it into an allowed identifier. Offline fixture manifests are separately approved and cannot contain live visitor data.

## Aggregation, access and approved retention

- Freeze fixed, non-overlapping UTC weeks for dashboard release using internal closed daily rollups. Always keep versions separate. Allow at most one metric-specific cohort dimension (for example query mode, measurement method or provider delivery class) with no cross-product, rolling window, custom time range, arbitrary slicing or raw drill-down. Use a fixed catalog of tables and rates. Query mode and provider class cannot be joined by the dashboard.
- Proposed minimum of 20 measured **operations** in a cell before release, including an availability and coverage check. Never interpret operations as distinct visitors. Suppress small histogram bins and complementary cells/totals if subtraction exposes a suppressed cell. Rates require eligible denominator coverage and sufficiently large numerator and complement. Omit quantiles if their support would reveal sparse cells. Emit a generic unavailable indicator without its reason or exact count. Use disjoint weekly snapshots with no overlapping rollups or alternative exports that defeat suppression. Staff-only exposure plus coarse releases limits reidentification and contribution skew without a formal privacy guarantee. No public dashboard.
- Require distinct authenticated, least-privilege staff/analyst access through a private admin surface, separate from anonymous cookies. Default deny. Restrict operational views to approved outputs and research reviewers to curated benchmark results. Raw event access is restricted to approved maintenance with audited administrative actions. Keep any access audit outside the research payload and forbid it from logging visitor data or raw inputs. No arbitrary export. Prefer no analytics view for unauthorized operators. Dashboard outage does not affect RAG.
- The approved policy preserves the existing **1 hour of visitor inactivity**. Retain sanitized events for **30 days** and aggregates and their derived releases for **365 days**. Approved controlled experiments have **indefinite retention** subject to bounded storage and operator-controlled deletion. Apply the respective expiry to derived copies and approved backups, or enforce stricter windows. Use closed days with a one-day grace before seal, then refuse late writes as known losses. Prune in bounded batch transactions independently of session cleanup. A session expiry cannot accelerate or extend the research retention clock.
- Keep DB/WAL/temporary files on the private research volume. Require reviewed backup/restore, operator access, permissions, bounded checkpointing and page reuse policies. Logical deletion alone cannot establish forensic erasure. Require a separately approved approach for physical media lifecycle and any backup encryption or erasure obligations. On restores enforce cutoffs and sealed-day protections before reopening collection and release.

## Delivery, failure isolation and bounds

- Each producer projects at a terminal boundary using only typed values and a small fixed set of observations. Performs no storage, network, or wait for space on the response path. Propose max 16 observations per operation and max 1,024 in-memory observations at 256 encoded bytes each, plus bounded object overhead. Drop newly offered observations when full and increment saturated, fixed-reason health counters. Do not launch a task per observation, spill to disk, or retry inside RAG.
- Use one dedicated writer off the event loop with one private connection, a private lease, and a bounded health/circuit state. Propose max 128 rows per transaction, 128 unapplied rows held for retry, a 250 ms busy bound and backoff with jitter outside request processing. Retry transient failures up to a bounded deadline (proposed 2 s per batch); fail closed for metrics if schema, permissions, storage or ownership are unsafe. Apply installation-specific hard volume quota (candidate 64 MiB including sidecars) plus bounded WAL/checkpoint policy. File size/free-space thresholds alone do not cap physical use. Stop collection on exhausted quota or no headroom; preserve RAG independence.
- In a batch transaction, insert with conflict handling on `event_id` only and increment the appropriate day/metric cell **only when the insert succeeds**. A retried ambiguous commit reuses IDs so rollups cannot double-count. An ID collision with different attributes is an invalid observation, not an upsert. Other constraint failures fail closed. Sealing and rollup state share the writer; a sealed day rejects replay or late insertion even after old event IDs have been pruned. Dashboard sees only complete sealed releases. No distributed exactly-once or durability guarantee for the volatile queue.
- Count offered, accepted, committed, duplicate, dropped and quarantined projections using bounded in-process counters. Track retry attempts separately from known dropped observations. Flush snapshots idempotently via the writer using a bounded in-flight retry receipt; never feed metrics failures back into the ordinary event queue. Emit only fixed aggregate diagnostic counters if persistent sink is unavailable. Report unknown queue losses after abrupt process death as unquantified, and avoid exact coverage claims during outages or saturation.
- Cancellation or expiry closes local measurement once, using the existing terminal path or a bounded finally guard; no extra fence waits or blocked cancellation. Attach no metrics data to durable query writes. On shutdown stop accepting observations, drain independently for up to a proposed 2 s, count known drops and discard the remainder. Never release RAG permits early or delay storage cleanup for telemetry. Close the writer after outstanding SQLite work settles or leave it to process teardown. Unavailable research storage never gates RAG readiness or a correct query result.
- Version SQLite migrations separately from the session store. Validate supported `user_version`, registry and schema before enabling collection. Migration is explicit, offline, reviewed and transactional per schema change with a private retention-compliant backup and tested rollback/restore. Unknown or mismatched schema disables metrics and raises a sanitized operator signal. Preserve old bucket definitions and compare or combine versions only when comparability is documented. Optional feature flag remains off until approved.

## Implementation plan and owner decisions

| Phase | Proposed scope and gate |
| --- | --- |
| R6.2 | Separate SQLite schema, migrations, private storage, disabled-by-default repository and writer, and bounded database retention. Test schema rejection, dedupe, rollback, overflow, expiry, outage and shutdown. Use disposable storage. |
| R6.3 | Instrument the verified ingestion, retrieval, generation and ASGI seams. Verify unavailable vs zero, replay, terminal cancellation, privacy projection and response isolation. Decide whether any temporary metrics need visitor exposure. |
| R6.4 | Add registered offline experiment import and quality metadata. Verify reproducibility against frozen R5 artifacts, deterministic fixtures and label provenance. Keep private content out. |
| R6.5 | Apply retention to derived releases and implement suppression and read-only staff dashboard contracts. Test expired data, sparse cohorts, complements and permission boundaries. No public exposure. |
| R6.6 | Integrated privacy and failure testing, no-regression verification, disposable cleanup, evidence and separately authorized Git checkpoint. |

The owner approved the architecture, privacy boundaries and retention policy and authorized R6.2. Live collection, staff access, release/suppression settings, backup operations, acceptable loss/completeness targets and visitor-facing temporary metrics remain subject to their later implementation and approval gates. Keep the independent human annotation gate, resource API opt-in gates, historical storage preservation, unresolved post-EOF Chromium cancellation issue, and public-release restrictions.

## Level 1 verification

Reviewed the index, query, budget, provider, admission and ASGI interfaces linked above, along with [application lifespan](../backend/app/main.py) and the [private runtime storage requirements](runtime-configuration.md). Verified the measurement boundaries against existing code and kept independent clocks, persistence and permissions in the proposal. No runtime or schema changes require regression execution. The R5.6 backend, frontend and Chromium results are inherited. No tests or deployments were started.
