# R5.1 dense retrieval baseline and quality analysis

**R5.1 COMPLETE.** The baseline is recorded against runtime checkpoint `c89fd74`. Production Top-K remains 4. The primary held-out result was Precision@4 **0.333**, Recall@4 **1.000**, Hit Rate@4 **1.000**, MRR@4 **1.000** and nDCG@4 **1.000**. These results describe a small labelled fixture.

## Architecture and dataset

The anonymous API indexes each selectable-text PDF page separately with 1,000-character recursive chunks and 200 characters of overlap. The index uses normalized 384-dimensional CPU embeddings from `sentence-transformers/all-MiniLM-L6-v2` revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. Chroma orders candidates by squared L2 distance within the verified owner scope and selected READY documents. The same encoder processes the submitted question. The ranker validates IDs, text, page and ascending distance. Retrieval-only SSE returns ranked passages. Optional generation renders the same evidence as JSON-escaped blocks alongside prior questions. It is disabled for this evaluation.

`docmind-dense-v1.0.0` contains the approved four-page handbook and a six-page synthetic companion, yielding 12 chunks. Seven calibration questions cover three answerable, one paraphrased, one ambiguous, one multi-document and one no-evidence case. Sixteen held-out questions cover five answerable, four paraphrased, one ambiguous, two multi-document and four no-evidence cases. Families are split by intent. Both splits share the corpus. Each authored relevance anchor names a document, one-based page and literal supporting text. The evaluator resolves the anchor to exactly one indexed chunk before ranking. No-evidence questions have empty labels and are analyzed separately. Generated citations supply no labels.

## Top-K comparison

Macro averages cover six labelled calibration and 12 labelled held-out questions. Latency covers every question, with two warm samples per cutoff in the first run. It includes query encoding, selection validation, Chroma lookup and rank validation. It excludes ingestion, startup, HTTP and generation.

| Split | K | Precision | Recall | Hit rate | MRR | nDCG | Full coverage | Median / p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Calibration | 1 | .833 | .667 | .833 | .833 | .833 | .500 | 52.0 / 77.2 |
| Calibration | 2 | .583 | .833 | .833 | .833 | .833 | .833 | 56.3 / 78.9 |
| Calibration | 4 | .333 | 1.000 | 1.000 | .889 | .917 | 1.000 | 56.6 / 85.1 |
| Calibration | 8 | .167 | 1.000 | 1.000 | .889 | .917 | 1.000 | 54.8 / 78.5 |
| Held out | 1 | 1.000 | .833 | 1.000 | 1.000 | 1.000 | .667 | 66.9 / 101.6 |
| Held out | 2 | .667 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 74.7 / 109.4 |
| Held out | 4 | .333 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 73.6 / 109.7 |
| Held out | 8 | .167 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 70.7 / 123.2 |

Two independent fresh stores produced matching corpus hashes, labels and cutoff metrics. Of 115 rank comparisons, 110 matched exactly. Five exchanged identical, equally relevant chunks at exact distance ties. The repeat's warm medians varied from 39.7 to 44.9 ms across splits and cutoffs. Use this run-to-run variation when interpreting latency differences between K values.

## Distances and observed weaknesses

| Split | Sample | Count | Min | Median | p95 | Max |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Calibration | Relevant pairs | 8 | .529 | 1.044 | 1.309 | 1.368 |
| Calibration | Irrelevant pairs on labelled queries | 64 | 1.112 | 1.704 | 2.017 | 2.029 |
| Calibration | Nearest on no-evidence queries | 1 | 1.105 | 1.105 | 1.105 | 1.105 |
| Held out | Relevant pairs | 16 | .584 | 1.051 | 1.304 | 1.369 |
| Held out | Irrelevant pairs on labelled queries | 128 | .762 | 1.637 | 1.962 | 2.104 |
| Held out | Nearest on no-evidence queries | 4 | .837 | 1.078 | 1.308 | 1.310 |

- All five no-evidence questions returned four passages at production K. The phone replacement question retrieved a laptop replacement policy. No-evidence distances overlap relevant distances, so this fixture gives no reliable rejection threshold.
- The calibration office paraphrase retrieved the same facilities text twice before the correct chunk at rank 3. K=2 missed that one calibration question. K=1 missed complementary evidence on both held-out multi-document questions and the ambiguous working-schedule question. All labelled chunks were present by K=4. In the elevator case, two distinct relevant chunk IDs carried identical text, so full chunk recall counted duplicated evidence.
- K=8 added no relevance coverage over K=4. On held-out questions, exact duplicates appeared in 12/16 Top-8 contexts versus 3/16 Top-4 contexts. Median formatted evidence grew from 1,273 to 2,405.5 characters. One archive lookup ranked three chunks from the same page in the first three slots, although only one named the retention period. The largest observed chunk used 138 of the encoder's 256 tokens. This corpus did not demonstrate encoder truncation. Generator token budgets and downstream answer quality were not measured.

## Verification, reproducibility and R5.2 readiness

The evaluator verified selected-document isolation, the foreign-session SSE fence and exact parity with the production Top-4 retrieval-only SSE response. Setup was corrected to use the existing HTTPS cookie constant and assert the application's terminal SSE `resource_not_found` event on the foreign request. No runtime code or assertions were weakened. See [reproduction instructions](dense-retrieval-baseline.md), [versioned questions and labels](../backend/tests/rag_dense_dataset_v1.json) and [recorded rankings and machine-readable baseline](../backend/tests/baselines/dense_v1_0.json).

The targeted backend run passed 107 tests with zero skips and one existing LangChain deprecation warning. The final evaluator unit rerun passed all five tests, including the duplicate-tie comparison. `pip check` and the historical evaluator's offline self-test passed. The 651-test full backend result is inherited from R4B.6. R5.1 changed only evaluation code, fixtures, tests and documentation. Disposable stores ran in non-networked, auto-removed Linux containers. The retained raw reports and SHA-256 manifest are under `%TEMP%/docmind-r51-verification/reports/`.

R5.2 can use this checkpoint as a fixed comparison. Expand coverage with a document-level holdout, closer distractors, more ambiguous and no-evidence questions, and longer documents that exercise token limits. Add evidence-fact group annotations so repeated text cannot inflate coverage. Use repeat runs on equivalent hardware before drawing latency conclusions. The current sample has ceiling effects and coarse labels on short pages that contain several facts. It supports regression detection on this corpus without establishing retrieval quality on visitor documents.

The anonymous resource APIs remain opt-in. Historical Chromium cancellation ordering remains unresolved and public release stays blocked. No paid APIs, external judges or new model downloads were used. R5.2 awaits explicit approval.
