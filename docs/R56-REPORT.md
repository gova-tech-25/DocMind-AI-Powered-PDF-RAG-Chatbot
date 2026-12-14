# R5.6 integrated evaluation and local Git checkpoint

**R5.6 COMPLETE. Overall R5 is COMPLETE.** This checkpoint covers the R5 implementation on `v1-anonymous` from `c89fd7459230036fc0245cb648d346d3e6a181ba`. Production retrieval uses normalized local MiniLM embeddings and the selected-document, owner-scoped Chroma probe. It returns up to four ranked passages with squared L2 distance. Fixed rejection thresholds, production deduplication and refill remain disabled.

## Cumulative R5 findings

| Phase | Finding and decision |
| --- | --- |
| [R5.1 dense baseline](R51-REPORT.md) | The frozen held-out fixture achieved Precision@4 of 0.333 and Recall@4 of 1.000 on its 12 labelled queries. Lower K fit this small holdout, while a calibration paraphrase needed rank 3. Higher K added duplicate evidence without improving recall. The production cutoff remains four. |
| [R5.2 relevance threshold](R52-REPORT.md) | The frozen candidate rejected one of 14 no-evidence questions and reduced held-out chunk recall from 95% to 90%. It failed the planned decision rule. The project owner accepted the AI-assisted second annotation for development. The reviewer reported knowing aggregate results. The reported answerability agreement is 59/60 with Cohen's κ of 0.9671, and C16 remains adjudicated ambiguous. Independent blind human review and metric reconciliation are mandatory for R8. |
| [R5.3 deduplication and refill](R53-REPORT.md) | The safe same-page rules offered no calibration benefit. Cross-location exact deduplication suppressed a labelled page, reducing held-out Recall@4 from 1.000 to 0.958. Refill did not recover the citation and added a median 23.0 ms of lookup on four affected queries. The latency measurement is inherited from R5.3. |
| [R5.4 context budget](R54-REPORT.md) | The packer preserves instructions and the current question. It fits whole ranked passages before an intact contiguous suffix of recent questions, with model-specific windows and output reserves. Matching local chat tokenizers provide exact counts. Unknown models use a conservative estimate. All 62 already-retrieved labelled fact groups survived the frozen context evaluation. |
| [R5.5 grounding and abstention](R55-REPORT.md) | Optional generation buffers structured excerpts, rejects malformed or unauthorized output before persistence, and attaches original document, chunk and page citations. It distinguishes partial answers, conflicts, clarification and insufficient evidence. A verbatim, correctly cited excerpt can still be irrelevant. R5.5 established textual provenance and protocol behavior using deterministic fixtures. |

Retrieval quality describes the ranker before budgeting. Context retention tracks what reaches the provider. Textual grounding establishes that output quotes were present in the budgeted evidence, with citations from the application's verified metadata. Semantic answer quality requires independent evidence. **Real-model answer quality remains unverified.** No generation provider is enabled by default, and retrieval-only operation requires no provider.

## Integrated verification

- The fresh full backend regression passed **699/699 with zero skips**. It includes controlled process-crash recovery, admission, ownership, cancellation and atomic-write cases. The 12 existing multipart and dependency warnings remain. This checkpoint used one complete backend run.
- Four Vitest unit tests exercised fragmented UTF-8, multiline SSE, terminal errors, abstention, premature EOF and cancellation on the shared frame reader. Frontend type checking and the production build passed.
- Python 3.13.18 matched all 141 active dependency pins and passed `pip check`. All six OpenAPI profiles exactly matched the saved R3.8 contracts. The first contract probe ran in the reused image's application directory and imported its bundled code. Running from a clean directory with the mounted R5 source produced the exact matches. The initial transcript is retained.
- R5.1 was rebuilt using the cached approved embedding model. All 115 ranking comparisons matched under the existing exact-distance duplicate-tie equivalence rule. Three rankings swapped identical, equally relevant chunks. Questions, chunk text, fixture hashes and cutoff metrics matched. Both R5.2 partitions were independently rebuilt and all 120 rankings and distances matched exactly. The frozen threshold was reapplied without selecting a new cutoff.
- The deduplication comparisons reproduced the original decisions and measurements. The budgeted-context and deterministic grounding evaluators reproduced their fixture results apart from timing. Post-budget evaluation retained all 62 already-retrieved fact groups. All 83 label-guided grounding replays and 14 authored protocol outcomes matched. The original experiments and review annotations stay intact. The historical evaluator self-test passed offline.
- Chromium passed 20/20 cases over local HTTPS through real nginx and Uvicorn, using a disposable certificate and certificate-specific browser pin. Both cold and warm runs covered selected-document isolation, disconnect, revocation, replay, provider failures, invalid output without persistence and valid abstention.

## Indexing HTTP 503 investigation

R5.5's first Chromium run failed in fixture setup with HTTP 503 while indexing a PDF. The archived transcript has the status but lacks the response detail and retry header. The original attempt remains in the evidence.

R5.6 held the real indexing admission permit in a disposable Uvicorn fixture and issued an authenticated index request through nginx over HTTPS. The response was `503`, `index_capacity`, with `Retry-After: 1`. The document record was unchanged, health stayed responsive, and retry reached READY after the permit was released. The instrumented cold and warm Chromium runs captured 54 `index_capacity` and three `upload_capacity` responses, all with HTTP 503 and `Retry-After: 1`. Setup recovered in both runs. The observed refusals were expected bounded admission, with no indexing regression reproduced. The historical response body cannot be recovered from the archived transcript, so its exact cause remains unconfirmed.

## Limitations and R6 readiness

The frozen fixtures are small and synthetic. The application enforces citation provenance and extractive grounding. It cannot independently establish relevance, truth, or entailment from a verbatim quote. Public ingress, certificate renewal, and the historical Chromium post-EOF cancellation discrepancy remain open. Resource APIs and optional generation stay opt-in. No paid API calls or new model downloads were used. R6 can start from this checkpoint after explicit approval, with the current resource controls and R8 annotation requirement preserved.

## Local checkpoint and cleanup

The single local commit `feat(rag): complete V1 retrieval and grounded response optimization` contains the 39 reviewed R5 files. The receipt at `%TEMP%/docmind-r56-verification/reports/git-checkpoint.json` records the resulting SHA, complete changed-file list and final status. The empty index and unchanged, untracked `backend/requirements-relaxed.txt` were verified. Only the local checkpoint branch advanced. The SHA-256 seals for R5.1–R5.5, including the AI-assisted annotation records and frozen datasets, were reconciled. All owned disposable Docker resources were removed and all 33 original volume names and labels matched. Only sanitized verification reports remain under the checkpoint's temporary directory.
