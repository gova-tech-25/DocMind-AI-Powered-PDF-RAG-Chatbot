# R5.3 evidence deduplication and retrieval optimization

**R5.3 COMPLETE. Retain the production retrieval path.** None of the evaluated strategies reduced redundancy on calibration while preserving both supporting evidence and citation provenance. Production selects up to four passages from the authorized document set and uses no fixed relevance cutoff. Deduplication and refill are confined to the offline study.

## Strategies and source behavior

The study compared same-page exact deduplication, same-page literal containment, and a diagnostic cross-location exact-text filter. The conservative rules keep the first ranked passage and its original chunk, document and page. They preserve different pages and documents, preserve overlapping chunks with unique content, and use no semantic similarity filter. The refill prototypes requested at most eight candidates per probe and performed at most one additional probe. Adaptive refill preserved the original Top-4 order and appended unseen candidates. Every profile returned at most four passages.

The frozen R5.1 companion repeats identical facilities text on pages 4 and 5. Its three archive chunks on page 6 overlap by 151 and 163 literal characters at consecutive boundaries, while the final chunk adds the retention period. There were no exact cross-document copies in these fixtures. The R5.2 corpora have one chunk per page and no exact repetitions. Cross-document citation preservation and distinct facts in similar text were covered by synthetic tests.

Selection used the 37 calibration queries and froze the baseline before scoring 46 held-out queries. Eligibility required fewer duplicates or smaller mean context, no lost labelled chunk or supporting fact, no suppressed distinct source location, no reduction in recall and no larger mean context on either calibration corpus. Both same-page strategies matched the baseline. The cross-location filter removed a repeated passage for C02 but suppressed a distinct page. A refill also increased mean calibration context from 1,360 to 1,473 characters on R5.1. No profile qualified.

## Quality and context

Macro precision uses a denominator of four. Macro recall, hit rate, MRR and nDCG apply to questions with labelled evidence. Duplicate rates and mean context use all questions. A supporting fact counts once when at least one passage in its evidence group is returned. Physical chunk recall and page provenance are tracked separately. R5.2’s report also records micro recall, which uses all relevant chunks as a single denominator. C16’s partial passage remains applicable to these retrieval metrics.

| Split and profile | P@4 | R@4 | Hit rate | MRR@4 | nDCG@4 | Queries with exact duplicates | Unique facts retained | Mean context chars |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| R5.1 calibration, baseline and same-page rules | .333 | 1.000 | 1.000 | .889 | .917 | 1/7 | 8 | 1,360 |
| R5.1 calibration, cross-location without refill | .333 | 1.000 | 1.000 | .917 | .939 | 0/7 | 8 | 1,328 |
| R5.1 calibration, cross-location with refill | .333 | 1.000 | 1.000 | .917 | .939 | 0/7 | 8 | 1,473 |
| R5.2 calibration, all profiles | .313 | .969 | 1.000 | .906 | .902 | 0/30 | 20 | 894 |
| R5.1 held out, baseline and same-page rules | .333 | 1.000 | 1.000 | 1.000 | 1.000 | 3/16 | 15 | 1,348 |
| R5.1 held out, cross-location without refill | .313 | .958 | 1.000 | 1.000 | .968 | 0/16 | 15 | 1,306 |
| R5.1 held out, cross-location with refill | .313 | .958 | 1.000 | 1.000 | .968 | 0/16 | 15 | 1,365 |
| R5.2 held out, all profiles | .297 | .969 | 1.000 | .969 | .957 | 0/30 | 19 | 879 |

The single Top-8 and adaptive Top-4-to-8 controls produced the same quality outcomes in the frozen comparisons. On R5.1 held-out H13, removing one facilities passage preserved the answerable fact but lost a labelled chunk and its page reference. Total supporting facts stayed at 15, while macro recall fell from 1.000 to .958. Cross-location suppression removed distinct page references on three R5.1 held-out queries. Refilling raised mean context above the baseline and recovered neither the suppressed page citation nor additional labelled facts. These held-out controls explain the trade-off and did not change the calibration decision.

## Live candidate cost and verification

The benchmark used the approved cached MiniLM model, disposable SQLite and Chroma storage, and the production selected-document probe and ranker. Each query had one warm, serial timing sample per profile with rotated profile order. Total time includes query embedding, validated retrieval and profile processing. A second probe reused the embedding. The measurements exclude HTTP, ingestion and generation.

| Corpus | Top-4 median / p95 | Same-page containment median / p95 | Single Top-8 median / p95 | Adaptive cross-location median / p95 |
| --- | ---: | ---: | ---: | ---: |
| R5.1, 23 queries | 40.2 / 57.6 ms | 42.4 / 56.9 ms | 43.2 / 56.9 ms | 41.8 / 70.3 ms |
| R5.2 calibration, 30 queries | 45.5 / 60.6 ms | 45.1 / 58.2 ms | 45.9 / 58.8 ms | 44.5 / 56.9 ms |
| R5.2 held out, 30 queries | 44.6 / 66.5 ms | 43.6 / 60.5 ms | 45.6 / 60.8 ms | 46.0 / 59.0 ms |

Single Top-8 doubled the requested candidate limit on every query. Adaptive cross-location refill made a second probe on 4/23 R5.1 queries and none on R5.2. On those four queries, the median paired increase in lookup time was **23.0 ms**. Adaptive refill requested four candidates normally and up to twelve across both probes on a refill. Only eight distinct candidates could enter compaction. The same-page containment strategy never refilled. The small indexes and single timing sample per profile limit performance conclusions.

Fresh SSE checks on all three disposable corpora matched direct production Top-4 ranking, excluded unselected documents, and fenced foreign conversations. A narrowed-selection fixture also forced a real Top-4-to-8 refill. Both probes returned evidence exclusively from the selected companion PDF. The offline prototype and tests cover exact copies, lexical containment, unique facts across overlapping chunks, multi-document citation retention, stable ordering, bounded refill and cancellation. The targeted suite passed **97 tests with zero skips**, including eight new evaluator tests, and `pip check` passed. The last full backend result of 651 tests is inherited. Frozen rankings, per-query latency and the calibration decision are retained under `%TEMP%/docmind-r53-verification/reports/`. The evaluators are [frozen comparison](../backend/eval_dedup.py) and [live candidate timing](../backend/tests/verification/dedup_live.py).

The isolated verification containers were removed. Historical volume names and labels matched the initial inventory. Verification used no paid inference or new model downloads. HEAD remains `c89fd74` and the R5.1 and R5.2 evidence is preserved.

## R5.4 readiness

Use the frozen R5.1 and R5.2 baselines and the existing selected-document Top-4 retrieval path. Revisit deduplication with longer documents, adjudicated overlapping evidence and a design that can carry every original source location when identical text is represented once. The current sample cannot establish value for a different corpus. Independent blind human annotation and subsequent metric reconciliation remain mandatory R8 criteria. Resource APIs remain opt-in. Historical Chromium cancellation ordering is unresolved, and public release stays blocked. R5.4 awaits explicit approval.
