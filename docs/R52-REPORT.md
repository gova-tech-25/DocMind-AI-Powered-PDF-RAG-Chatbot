# R5.2 dense relevance threshold calibration

**R5.2 COMPLETE under the revised development acceptance criteria.** The project owner explicitly approved accepting the AI-assisted annotation review of all 60 questions for R5.2 and moving independent blind human validation and subsequent metric reconciliation to mandatory R8 acceptance criteria. The frozen cutoff failed the held-out decision rule. Production keeps Top-K = 4 without a fixed rejection threshold.

## Dataset and protocol

`docmind-threshold-v1.0.0` has 60 questions across six newly authored synthetic policy PDFs. Each partition has 30 questions, three documents, 15 chunks, 16 answerable questions and 14 no-evidence questions. The document and question families are disjoint. Calibration covers Orchard and Maple. The holdout covers Lake and Ridge. No R5.1 holdout distances were used to choose the cutoff.

| Partition | Direct answerable | Paraphrase | Multi-document | Hard negative | Near-topic no evidence |
| --- | ---: | ---: | ---: | ---: | ---: |
| Calibration | 9 | 2 | 5 | 7 | 7 |
| Held out | 9 | 3 | 4 | 6 | 8 |

Each annotation names a document, one-based page and literal span. The runner resolves each span against the indexed chunks before searching. Fact groups represent separate parts of the question, with interchangeable passages allowed within a group. A question's complete support requires every fact group. No-evidence cases have no complete answer in the selected corpus. Hard negatives put the answer for a different organization, role or condition nearby. The blind packet omits proposed labels, categories and distances. The composition and results tables below preserve the original experiment. The reconciliation section records the adjudicated question label and rescoring separately.

The runner reused cached MiniLM revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`, normalized 384-dimensional embeddings, the production splitter and squared L2 ranking. It kept Top-4 for scoring and used the full synthetic corpus only to analyze distances. The filter is inclusive, `distance <= cutoff`. The calibration sweep checked all 120 observed Top-4 distances. It froze `1.0818090438842773` before collecting and scoring the fresh holdout. The [protocol](relevance-threshold-calibration.md) defines the constrained selection and the [dataset](../backend/tests/rag_threshold_dataset_v1.json) records the source annotations.

## Distance overlap

Distances are lower for nearer matches. Irrelevant pairs below are drawn from answerable questions. Nearest no-evidence describes the highest-scoring passage on each question with no answer.

| Partition | Sample | n | Min | Median | p95 | Max |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Calibration | Relevant | 21 | .321 | .704 | 1.082 | 1.426 |
| Calibration | Irrelevant | 219 | .556 | 1.489 | 1.952 | 2.138 |
| Calibration | Nearest no-evidence | 14 | .326 | .798 | 1.272 | 1.514 |
| Held out | Relevant | 20 | .438 | .685 | 1.117 | 1.353 |
| Held out | Irrelevant | 220 | .761 | 1.463 | 1.878 | 2.140 |
| Held out | Nearest no-evidence | 14 | .536 | .807 | 1.042 | 1.214 |

The Lake Workshop laser-registration question had no annotated registration instructions. Its closest passage, the prerequisite safety session, scored `.536`. The commercial booking question retrieved rules for nonprofit groups at `.557`. Both pass the frozen cutoff and illustrate why distance alone cannot resolve entity, eligibility or missing-detail questions.

## Precision and recall trade-offs

Percentages below show chunk-level precision, full-corpus recall and F1 alongside question-level false acceptance and false rejection. Calibration-only comparison points illustrate the tighter cutoffs. The holdout was evaluated with the single frozen candidate and the unfiltered reference.

| Partition | Cutoff | Chunk precision | Chunk recall | Chunk F1 | No-evidence false acceptance | Answerable false rejection |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Calibration | None | 16.7% | 95.2% | 28.4% | 100.0% | 0.0% |
| Calibration | 0.8 | 48.1% | 61.9% | 54.2% | 50.0% | 31.3% |
| Calibration | 1.0 | 40.9% | 85.7% | 55.4% | 64.3% | 6.3% |
| Calibration | Frozen 1.081809 | 33.9% | 95.2% | 50.0% | 71.4% | 0.0% |
| Calibration | 1.2 | 21.5% | 95.2% | 35.1% | 92.9% | 0.0% |
| Calibration | 1.4 | 18.0% | 95.2% | 30.3% | 92.9% | 0.0% |
| Calibration | 1.6 | 16.7% | 95.2% | 28.4% | 100.0% | 0.0% |
| Held out | None | 15.8% | 95.0% | 27.1% | 100.0% | 0.0% |
| Held out | Frozen 1.081809 | 25.4% | 90.0% | 39.6% | 92.9% | 0.0% |

On calibration, the frozen cutoff removed 61 of 100 initially returned irrelevant chunks and zero of 20 returned relevant chunks. It abstained on 4/30 questions, compared with zero unfiltered. On the holdout it removed 48 of 101 irrelevant chunks and one of 19 returned relevant chunks. These are 52.5% chunk false acceptance and 5.3% chunk false rejection under the filter. It abstained on 1/30 questions. Question-level F1 rose from 69.6% to 71.1% and complete support stayed at 15/16. Any relevant support fell from 16/16 to 15/16. H07 kept an irrelevant Lake passage while the cutoff removed the only relevant retrieved passage, about Ridge printed-book limits. The unfiltered Top-4 already missed the Lake checkout limit for H07.

## AI-assisted annotation reconciliation

The supplied review covers all 60 unique questions. Its dataset hash, question text and split assignments match the blind packet. All 41 supporting spans match their cited fixture pages and resolve to the original indexed chunks. The review was an AI-assisted source-only second annotation. The reviewer reports having seen aggregate experimental results while individual original labels and rankings were withheld. The owner accepted this provenance for development. Independent blind human validation is deferred to R8.

| Comparison | Raw agreement | Cohen’s κ |
| --- | ---: | ---: |
| Answerability with three labels | 59/60 (98.3%) | 0.9671 |
| Fully answerable vs. all other labels | 59/60 (98.3%) | 0.9666 |
| Binary chunk relevance across all question–chunk pairs | 900/900 (100%) | 1.0000 |

The nominal answerability counts are 31 fully answerable agreements, 28 unanswerable agreements and one original fully answerable judgment marked ambiguous in the review. The chunk tally includes 41 relevant and 859 irrelevant pairs. It measures agreement on these fixtures.

**Adjudication for C16.** The question asks about afternoon guest entry without specifying a time. Orchard Operations page 2 specifies East Gate access with a staff escort after 3 p.m. The earlier afternoon is unspecified. The adjudicated label is **ambiguous**. The page remains relevant as partial evidence. C16 is excluded from the primary binary question metrics and retained in the chunk metrics.

Rescoring with the original frozen cutoff of `1.0818090438842773` leaves all chunk metrics unchanged. On the 29 unambiguous calibration questions, false acceptance still falls from 14/14 to 10/14, question F1 rises from 68.2% to 75.0%, complete fact-group coverage stays at 14/15 and abstention rises from 0/29 to 4/29. Counting C16 as not fully answerable in a sensitivity check gives a filtered false-acceptance rate of 11/15. All held-out metrics and confidence intervals reproduced exactly. The cutoff was kept fixed throughout reconciliation.

The raw review, adjudicated labels, rescored metrics and pre-review report are preserved separately under `%TEMP%/docmind-r52-verification/reports/annotation-reconciliation/`. The original dataset and frozen experiment remain in their existing locations. The six affected evaluator tests passed. Broader regression results were reused.

## Uncertainty and R5.3 readiness

On the holdout, the reduction in no-evidence false acceptance was 7.1 points, below the planned 20-point minimum. The 95% paired family-bootstrap interval for the candidate-minus-reference difference was −21.4 to 0.0 points. Chunk recall fell 5.0 points with an interval of −15.8 to 0.0 points, below the −5-point lower-bound requirement. Complete fact-group coverage and binary answerable acceptance showed no observed change. The bootstrap used 5,000 draws across intent families. Two small synthetic corpora, repeated questions within families, one page per chunk and provisional labels limit generalization. The experiment measures retrieval and abstention, with generation disabled.

The targeted suite passed 100 tests with zero skips, including production retrieval, selection and isolation regressions. The final metric and partition checks passed 6/6. Each partition was rebuilt in a separate disposable store and reproduced 60 rankings exactly. The frozen cutoff and holdout evidence are hash-linked. Both runs verified production SSE Top-4 parity, narrowed selection isolation and the foreign-session fence. `pip check` passed. The 651-test full backend result is inherited from R4B.6. Disposable containers were removed, the 33 baseline Docker volume names and labels were preserved, and the evidence is retained in `%TEMP%/docmind-r52-verification/reports/`.

The R5.1 baseline hashes match, and HEAD stays at `c89fd74`. Resource APIs remain opt-in. No paid calls or model downloads were used. The historical Chromium discrepancy and public-release gate remain open.

**Decision and R5.3 readiness.** Keep Top-4 unfiltered. The held-out result still fails the minimum false-acceptance improvement and the chunk-recall confidence requirement. R5.3 is ready to use the frozen R5.1 baseline and preserved R5.2 evidence once explicitly approved. Public-release restrictions remain in force.

### Mandatory R8 acceptance criteria

1. Obtain independent blind human annotations for all 60 R5.2 questions. Give reviewers the fixture passages and questions while withholding prior labels, rankings, and aggregate results. Retain reviewer provenance and the original human judgments separately from the development annotations.
2. Report raw agreement and Cohen’s κ where applicable, adjudicate disagreements with source evidence, and reconcile affected chunk and question metrics against the sealed R5.2 experiment. Preserve the original labels, adjudication records and scores. Use the original frozen cutoff for the comparison and keep the holdout out of threshold tuning.
