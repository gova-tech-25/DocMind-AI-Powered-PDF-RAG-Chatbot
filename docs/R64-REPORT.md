# R6.4 benchmark and experiment tracking

**R6.4 COMPLETE.** The local, operator-only benchmark CLI uses the R6.2 research SQLite store. Anonymous runtime and retrieval behavior remain unchanged. HEAD remains `13f9c0d59507c1eaf82be1704546948498408033`.

## Approved datasets and methods

| Profile | Versioned input and policy | Persisted results |
| --- | --- | --- |
| `dense-r51` | R5.1 frozen synthetic fixture, handbook PDF and original manually selected page/chunk spans. The byte-level dataset and PDF hashes are pinned. Calibration and held-out remain separate. | Macro Precision@K, Recall@K, MRR, nDCG and Hit Rate for labelled answerable queries at K = 1, 2, 4 and 8. Also median and p95 total lookup latency across timed trials. |
| `threshold-r52` | Original R5.2 labelled synthetic dataset, evaluated separately for calibration and held-out. The dataset hash seals split definitions and labels. The previous AI-assisted development review saw aggregate results, and C16 remains separately adjudicated. | Macro rank metrics and micro chunk precision/recall at unfiltered K = 4. The CLI never fits or enables a cutoff. |
| `grounding-r55` | Approved R5.1 frozen ranks, fresh R5.2 ranks, and the existing R5.4 context and R5.5 authored grounding evaluators. Authored cases and labelled playback are separate from a model evaluation. | Passage and labelled-fact retention after context packing, citation completeness of labelled playback, structural citation validity, supported-claim rate, authored case correctness, abstention accuracy and false abstention. Real-model correctness is explicitly unavailable. |

The registry describes approved synthetic and public provenance. This release registers only the three approved synthetic profiles. Registering a public corpus requires reviewed rights/provenance, pinned hashes and evaluator support. The CLI accepts a profile key and offers no arbitrary dataset path, file upload, visitor conversation import or custom evaluator command. Fixture changes fail integrity checks, including checkout line-ending conversions on registered text assets. The R5 reports and original labels remain preserved. Independent blind human annotation and frozen-cutoff reconciliation remain mandatory for R8.

## Storage and reproducibility

SQLite schema V3 adds `benchmark_experiment`, `benchmark_run` and `benchmark_package`. An experiment has its own UUID, registry version, approved profile and dataset manifest digest. Each run has a different UUID, a per-experiment ordinal, Git SHA and dirty flag, verified or operator-declared Git provenance, a bounded code digest, runtime package versions, Python version and CPU architecture, UTC start and completion minutes, a fixed terminal status and a sanitized failure reason. Versioned registry metadata resolves the dataset digests, annotation method, split policy, MiniLM revision, retrieval settings, context budget and evaluator version. The worker uses two CPU threads per numerical library and Python hash seed 0. There is no stochastic model generation.

The existing validated configuration and result relations retain the metrics and declared denominators. Shape checks require the exact result keys for the approved profile, and results use deterministic evaluation provenance. Coverage is recorded where applicable. Zero remains a valid measurement, and an unavailable score has a null value. Split IDs 1, 2 and 3 denote calibration, held-out and authored protocol cases. Stratum 0 is primary, 3 is micro chunk averaging, 4 and 5 are passage and labelled-fact retention, and 6 is unavailable real-model correctness. R5.1 latency strata encode the cutoff and quantile as `10*K+1` for the median and `10*K+2` for p95. Grounding's token-budget fallback is estimated, and only passage/fact counts are persisted. The authored case correctness and claim metrics apply to known inputs, with no general claim about real-model or visitor-answer quality.

For the rank metrics, Precision@K uses K as the per-question denominator, Recall@K uses all labelled relevant chunks, MRR uses the reciprocal rank of the first hit, Hit Rate measures whether any hit occurred, and nDCG compares binary discounted gain with the ideal ranking. Macro metrics average eligible answerable questions and record total-question coverage. The R5.2 micro rows instead divide pooled relevant returns by all returned chunks or all labelled chunks. Timing sample counts refer to repeated queries, including no-evidence questions. The grounding profile divides retained passages or facts by those present before context packing, citation correctness by the assessed citation or claim count, and abstention results by their separately labelled eligible cases.

A run row starts before evaluator execution. Completion inserts the result and its linkage in one transaction. The same run UUID returns its existing result or terminal failure, while a new UUID records a legitimate repetition. Timeout and cancellation record no results. The next operator command marks a run abandoned by a previous lease owner as interrupted. Results and telemetry share a database but have no session or visitor links. Experiments have no time-based expiry. An explicit operator deletion removes one experiment, its runs and their linked results. V1 and V2 are distinct config versions in the persistence model. All implemented CLI profiles use V1.

## Local usage

Use the pinned Linux environment, cached approved MiniLM model, and an explicitly provisioned private research directory. The CLI acquires the existing exclusive store lease. Use it while the application writer is stopped, or target a separate approved research volume. Keep the dedicated filesystem quota for the database, rollback journal and auxiliary files.

```sh
cd backend
export RESEARCH_METRICS_ROOT=/path/to/private/research
python -m research_benchmark catalog
python -m research_benchmark create dense-r51
python -m research_benchmark run EXPERIMENT_UUID --run-id NEW_RANDOM_UUID
python -m research_benchmark show RUN_UUID
python -m research_benchmark delete EXPERIMENT_UUID
```

A duplicate submission uses the original `--run-id`. A deliberate repeat uses a new independently generated UUID. Run deadlines default to 150 seconds with a 1–300 second allowed range. The operator can inspect a timeout or failure with `show`. In a Git-free container provide the verified host SHA and dirty state via `--git-commit` and `--dirty`; persisted provenance is marked declared. Use a read-only source/model mount and `--network none` for isolated runs.

The supervisor runs one evaluator at a time per research-store lease. It filters the environment, uses offline model flags, suppresses worker logs, caps returned aggregates at 64 KiB, checks scratch against 128 MiB and 2,048 entries, and terminates the process group on timeout or cancellation. The Linux workers have a 120 CPU-second hard limit, a 12 GiB virtual address-space limit and a 64 MiB per-file limit. Scratch scans are a guard between checks, so use a separate scratch quota for a hard physical bound. The existing 24 MiB SQLite main-file ceiling remains, with up to 512 experiments and 128 runs per experiment. Launch the evaluator with disposable scratch when operator process loss must not leave files on a shared host.

## Verification and handoff

- **Shared persistence and evaluators:** 56 focused checks and 742/742 backend regression tests passed with zero skips. `pip check` and the offline evaluator self-test passed. The full suite covered the final database schema and preceded the last offline-only grounding corrections. Ten additional benchmark tests covered the compact baseline adapter and experiment handling. Chromium was unnecessary because this milestone adds no browser or SSE interface changes.
- **Fresh local CLI reproduction:** Two R5.1 runs matched all 40 frozen rank-quality cells with 16 fresh timing cells. Both R5.2 partitions matched all 14 metrics derived from their sealed rankings. Reusing a run UUID preserved the original result. A new UUID produced a separate run. A forced one-second deadline recorded failure without a partial result.
- **Grounding and context:** The fresh CLI produced and retrieved all 12 aggregate cells, matching the projection from sealed R5.6 inputs. It retained all 62 already-retrieved labelled fact groups. The authored tests returned 6/6 valid citations and explicitly unavailable real-model answer correctness.
- **Failures diagnosed:** The initial focused suite exposed implicit SQLite indexes in the schema comparison. Restricting the comparison to explicit schema SQL fixed database reopen and migrations. Initial grounding runs had no partial results. The adapter had to expand the frozen compact case map, translate the `squared_l2` column and verify rebuilt passage text against frozen digests. A subsequent diagnostic isolated HTTP 403 to settings cached before the disposable environment was installed. The evaluator now initializes the disposable dense environment before importing grounding services.

R6.4 verification ran with network disabled and read-only source and cached model mounts. No inference API or model download was used. Disposable Docker resources were removed and sanitized transcripts remain under `%TEMP%/docmind-r64-verification/reports/`.

R6.3 measured pooled median changes of +6.683 ms for retrieval SSE and +5.870 ms for buffered generation SSE with larger variation between baseline trials. Those timing results do not isolate instrumentation overhead. The temporary source-only snapshot from R6.3 remains at `%TEMP%/docmind-r63-verification/baseline/` after the execution policy rejected its removal. R6.4 preserves that record.

No changes to production Top-K = 4, thresholding, deduplication, resource opt-in, public ingress or the Chromium cancellation gate are part of R6.4. R6.5 can build the authorized read-only, suppressed dashboard and release-retention views on top of the established schemas after explicit approval.
