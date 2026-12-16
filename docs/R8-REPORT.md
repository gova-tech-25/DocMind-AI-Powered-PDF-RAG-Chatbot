# R8 — V1 research evaluation and engineering acceptance

**R8 COMPLETE UNDER REVISED ENGINEERING ACCEPTANCE CRITERIA — INDEPENDENT HUMAN VALIDATION DEFERRED**

The owner-approved 23-case Groq run delivered 15 validated generation responses and eight retrieval-only outcomes. AI-assisted review of the full evidence found 12 fully correct answers, one partially correct answer and two correct abstentions. Strict end-to-end semantic success was **14/23 (60.9%)**. The prior provisional result was **13/23 (56.5%)**. This small controlled benchmark supports provisional engineering acceptance. Independent human validation and public deployment remain open.

## Evidence and method

- **Configuration** `docmind-dense-v1.0.0`, seven calibration and 16 held-out questions, frozen `dense_v1_0.json`, MiniLM revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`, normalized squared L2, unfiltered Top-K = 4, 1,000-character chunks with 200-character overlap. The benchmark CLI replays the frozen ranks and uses the existing context budget and structural validator. Groq `openai/gpt-oss-120b` supplied all 15 recorded generation responses. The owner run provides no Gemini evaluation.
- **Fresh offline checks** All 29 archive files matched the original temporary copies by SHA-256. All 23 individual results matched the consolidated results and semantic packet. Frozen question/label records, 92 ranked passages and all 14 cited excerpts matched source evidence. The report below is the reconciled record. The archive, prior provisional reports and frozen labels were preserved.
- **Judgment** Reviewed every question, supplied answerability label, full retrieved passage, rendered response and reference. Correctness asks whether the response answers the ordinary reading of the question. Completeness requires each distinct fact needed to answer that reading. Identical facts on duplicate pages count once. Faithfulness checks the claim against the full passage. Attribution checks the source ID, document, page and chunk. Preview sufficiency checks whether the preview itself contains the cited quote. Retrieval-only cases contribute to the end-to-end denominator and receive no generated-answer credit.
- **Provenance** These semantic judgments are AI-assisted, with prior provisional judgments available to the evaluator. The owner deferred the 60 independent R5.2 relevance reviews and 23 human semantic reviews. Existing AI-assisted R5.2 agreement remains development evidence. Human agreement and publication-grade accuracy are unavailable.

## Historical retrieval results

Frozen R5.1 Top-4 macro metrics use six labelled calibration and 12 labelled holdout questions. Calibration precision/recall/hit rate/MRR/nDCG were .333/1.000/1.000/.889/.917. Held-out values were .333/1.000/1.000/1.000/1.000. See the original denominator and label definitions. [R5.1 report](R51-REPORT.md)

R5.2 used 30 questions per split. Historical chunk precision/recall/F1 were 16.7%/95.2%/28.4% unfiltered and 33.9%/95.2%/50.0% at the frozen cutoff on calibration. Held-out values were 15.8%/95.0%/27.1% unfiltered and 25.4%/90.0%/39.6% filtered. Held-out no-evidence false acceptance fell from 14/14 to 13/14. The AI-assisted C16 adjudication preserved chunk metrics and held-out results. The cutoff `1.0818090438842773` remains rejected and production Top-K stays at four. [R5.2 report and original versus adjudicated results](R52-REPORT.md)

## Case reconciliation

**Expected** A = answerable (including paraphrases and multi-document cases), N = no answer in evidence, Amb = source dataset flags ambiguity. **Mode** G = Groq generation, R = retrieval only. **Yes** in the last three evidence columns means the returned quote is supported, its citation is correctly attributed, or its preview contains that quote, respectively. A dash means the outcome provides no generated claim or applicable measurement.

| ID | Split | Expected | Mode | Correctness / completeness | Faithful | Citation | Preview | Abstention | Final judgment and evidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| C01 | Cal | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 gives the street address and city. Archived response reconstructed from captured output. |
| C02 | Cal | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S3 gives both the requested city and street address. |
| C03 | Cal | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 gives 30 days from travel. |
| C04 | Cal | A | R | — | — | — | — | — | Retrieval only. S1 has written finance approval, and S2 has the cap. Cause undiagnosed. |
| C05 | Cal | Amb | G | Correct fact / incomplete | Yes | Yes | Yes | — | Partially correct. S2 covers the $500 reimbursement cap. The reply presents that reading alone, without distinguishing the $80 rail allowance in S1 or clarifying which limit was meant. |
| C06 | Cal | A | R | — | — | — | — | — | Retrieval only. S1 supplies the MFA requirement. Cause undiagnosed. |
| C07 | Cal | N | R | — | — | — | — | No generated abstention | Retrieval only. No ticker appears in the supplied pages. Cause undiagnosed. |
| H01 | Held | A | R | — | — | — | — | — | Retrieval only. S1 gives 20 vacation and 10 sick days. Cause undiagnosed. |
| H02 | Held | A | R | — | — | — | — | — | Retrieval only. S1 gives both leave amounts. Cause undiagnosed. |
| H03 | Held | N | R | — | — | — | — | No generated abstention | Retrieval only. The cited leave policy gives no parental leave terms. Reported timeout, stage unknown. |
| H04 | Held | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 gives the 12-character minimum. The additional rotation clause is supported. |
| H05 | Held | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 specifies rotation every 90 days. The additional length clause is supported. |
| H06 | Held | N | R | — | — | — | — | No generated abstention | Retrieval only. The supplied security and expense pages name no reimbursable password manager. Reported metadata connection timeout. |
| H07 | Held | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 gives the three-year laptop cycle. |
| H08 | Held | N | G | — | — | — | — | Correct | Correct abstention. S1’s equipment policy covers laptops and says nothing about phone replacements. |
| H09 | Held | Amb | G | Correct / complete on ordinary reading | Yes | Yes | Yes | — | Fully correct. S1 explicitly gives standard hours and days. S2 governs remote-work location and approval. The question asks for neither. |
| H10 | Held | A | R | — | — | — | — | — | Retrieval only. S2 gives remote days and approval, and S1 gives the privacy-screen rule. Reported grounded-answer validation failure. |
| H11 | Held | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 identifies the badge desk and S2 gives orientation timing. |
| H12 | Held | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 gives five business days before the client visit. |
| H13 | Held | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 names the facilities response desk. S2 duplicates the same instruction. |
| H14 | Held | A | G | Correct / complete | Yes | Yes | No | — | Fully correct. The full S1 archive passage gives six years. The 300-character preview ends before that sentence. |
| H15 | Held | N | G | — | — | — | — | Correct | Correct abstention. The weekday facilities desk hours establish no weekend repair-team schedule. |
| H16 | Held | A | G | Correct / complete | Yes | Yes | Yes | — | Fully correct. S1 sets mentor check-in after the first week. |

**Change from the provisional report.** H09 moved from partial to fully correct because the direct standard-hours answer covers the ordinary reading of “normal working schedule.” The remote-day policy is relevant only to an alternate reading about where work happens. The historical ambiguity label remains intact. Counting H09 as partial under the broader reading gives the provisional 11 fully correct, two partial, and 13/23 strict end-to-end successes. No other final judgment changed.

## Reconciled metrics

Each cell gives numerator/denominator and its percentage. Cases with retrieval-only outcomes stay in all case-level denominators that apply. Citation and faithfulness rates describe accepted answers, so they exclude any rejected provider drafts. Qualitative judgments use the AI-assisted case rubric above.

| Metric and formula | Calibration | Held out | Total | Method or limitation |
| --- | ---: | ---: | ---: | --- |
| Generation success = validated generated responses / all cases | 4/7 (57.1%) | 11/16 (68.8%) | 15/23 (65.2%) | Recorded mode includes valid abstentions. |
| Retrieval-only = retrieval-only outcomes / all cases | 3/7 (42.9%) | 5/16 (31.3%) | 8/23 (34.8%) | Recorded mode gives no semantic credit. |
| Answer rate = generated answers / all cases | 4/7 (57.1%) | 9/16 (56.3%) | 13/23 (56.5%) | Recorded answered status includes the partial answer. |
| Abstention rate = generated abstentions / all cases | 0/7 (0%) | 2/16 (12.5%) | 2/23 (8.7%) | Recorded insufficient-evidence status. Both were successful generation responses. |
| Strict answer correctness = fully correct answers / generated answers | 3/4 (75.0%) | 9/9 (100%) | 12/13 (92.3%) | AI-assisted. H09’s interpretation affects this result. |
| Partial answer rate = partially correct answers / generated answers | 1/4 (25.0%) | 0/9 (0%) | 1/13 (7.7%) | AI-assisted. C05 is the partial answer. |
| Generated-response semantic success = (fully correct answers + correct abstentions) / generated responses | 3/4 (75.0%) | 11/11 (100%) | 14/15 (93.3%) | Conditional on generation succeeding. Provisional total was 13/15 (86.7%). |
| End-to-end semantic success = (fully correct answers + correct abstentions) / all cases | 3/7 (42.9%) | 11/16 (68.8%) | 14/23 (60.9%) | Includes every retrieval-only outcome. Provisional total was 13/23 (56.5%). |
| Citation correctness = correctly attributed cited excerpts / cited excerpts | 4/4 (100%) | 10/10 (100%) | 14/14 (100%) | Automated frozen source ID, file, page and chunk checks. Excerpt count is the unit. |
| Evidence faithfulness = excerpts expressing claims supported by the full passage / cited excerpts | 4/4 (100%) | 10/10 (100%) | 14/14 (100%) | Automated quote matching plus AI-assisted reading. Full-passage support permits partial answers. |
| Preview sufficiency = previews containing the quote / cited excerpts | 4/4 (100%) | 9/10 (90.0%) | 13/14 (92.9%) | Automated normalized-text check. H14 is the sole miss. |
| Abstention precision = correct generated abstentions / generated abstentions | 0/0 (unavailable) | 2/2 (100%) | 2/2 (100%) | Answerability and full-source review. Two observations overall. |
| End-to-end abstention recall = correct generated abstentions / all no-evidence questions | 0/1 (0%) | 2/4 (50.0%) | 2/5 (40.0%) | C07, H03 and H06 had no generated response. The two ambiguous cases remain in overall semantic metrics and outside this no-evidence denominator. |

## Verification limits and handoff

- **Regression evidence reused** 39 unique passing tests across separate Windows and Linux runs (9 cloud generation, 18 grounded answers, 12 providers). The final offline Linux run on `docmind-r4a1-tests:verification` passed 30 tests with zero skips and two warnings in 12.94 s. The owner’s syntax checks passed. Fresh tracked whitespace checks passed. The Groq regression checks the adapter’s base URL and leaves the final HTTP path outside its assertion. The legacy Windows Beanie/PyMongo conflict remains. V1 uses SQLite.
- **Run limitations** The attempt ledger has three entries. C01 was reconstructed from captured output. Diagnostics were introduced during the run. The archived `errors.log` is empty. The provisional report records H03’s timeout at an unknown stage, H06’s metadata connection timeout and H10’s grounded-answer validation failure. Five retrieval-only causes remain undiagnosed. The archive is local storage alongside the original temporary material. This continuation made zero external API requests and ran no regressions or benchmarks.
- **Approval gates** Engineering research acceptance is met. Independent blind human annotation and metric reconciliation remain future research requirements. The small fixture, AI evaluator bias and sample coverage limit generalization. The public-release gate remains open, including historical Chromium post-EOF cancellation, a separate research filesystem quota and public ingress and certificate-renewal verification. The default-off analytics adapter, cloud benchmark boundary, privacy suppression, resource API opt-in and unfiltered Top-K remain in effect.
- **R9 and checkpoint** R9 is ready for owner review under the revised criteria and awaits explicit approval. Branch `v1-anonymous` remains at `30348d4a3d7a6b1119144523fb96f3175f7683c3`. A local checkpoint is ready for owner review of the scoped evaluator, provider changes, affected tests and research documentation. The raw archive stays outside Git and `backend/requirements-relaxed.txt` stays untracked.
